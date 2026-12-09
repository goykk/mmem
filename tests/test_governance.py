from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.governance.arbitration import resolve_dispute
from mmem.governance.authz import (
    ADMIN,
    ENGINEER,
    EXPERT,
    MANAGER,
    PermissionDenied,
    Principal,
    ScopeViolation,
    can,
    describe_matrix,
    guard_scope,
)
from mmem.governance.deletion import purge_event
from mmem.ingest.events import EventInput, append_event, ensure_tenant
from mmem.retrieval.service import search

TENANT = f"test_gov_{uuid.uuid4().hex[:8]}"
SITE = "S1"


def _principal(role: str, site: str = SITE, tenant: str = TENANT) -> Principal:
    return Principal(tenant_id=tenant, site_id=site, actor=f"{role}-1", role=role)


@pytest.fixture
def conn():
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过治理测试")
    apply_schema()
    with session() as c:
        ensure_tenant(c, TENANT)
        yield c


# ------------------------------------------------------------------ 权限矩阵


def test_role_matrix_matches_plan():
    matrix = describe_matrix()
    assert "search" in matrix[ENGINEER] and "delete" not in matrix[ENGINEER]
    assert "judge_dispute" in matrix[EXPERT] and "delete" not in matrix[EXPERT]
    assert matrix[MANAGER] == ["report"]
    assert {"delete", "export", "audit_query"} <= set(matrix[ADMIN])


def test_engineer_cannot_delete(conn):
    with pytest.raises(PermissionDenied):
        purge_event(conn, _principal(ENGINEER), event_id=str(uuid.uuid4()))
    conn.rollback()


def test_manager_cannot_search(conn):
    with pytest.raises(PermissionDenied):
        search(
            conn,
            principal=_principal(MANAGER),
            context={"asset_model": "X-200", "batch": "B2024Q3", "fault_code": "E1042"},
        )
    conn.rollback()


def test_denied_action_is_audited(conn):
    with pytest.raises(PermissionDenied):
        purge_event(conn, _principal(ENGINEER), event_id=str(uuid.uuid4()))
    conn.rollback()
    row = conn.execute(
        "select count(*) from audit_log where tenant_id = %s and action = 'authz.denied'",
        (TENANT,),
    ).fetchone()
    assert row[0] >= 1


# ------------------------------------------------------------------ 作用域


def test_cross_tenant_scope_is_rejected(conn):
    with pytest.raises(ScopeViolation):
        guard_scope(conn, _principal(ADMIN), tenant_id="other-tenant", site_id=SITE)
    conn.rollback()
    row = conn.execute(
        "select count(*) from audit_log where tenant_id = %s and action = 'scope.violation'",
        (TENANT,),
    ).fetchone()
    assert row[0] >= 1


def test_cross_site_scope_is_rejected(conn):
    with pytest.raises(ScopeViolation):
        guard_scope(conn, _principal(ADMIN, site="S1"), tenant_id=TENANT, site_id="S2")
    conn.rollback()


def test_search_only_returns_own_site(conn):
    other = Principal(tenant_id=TENANT, site_id="S2", actor="e2", role=ENGINEER)
    result = search(
        conn,
        principal=other,
        context={"asset_model": "X-200", "batch": "B2024Q3", "fault_code": "E1042"},
    )
    assert result.total_shown == 0, "S2 不应看到 S1 的经验"


# ------------------------------------------------------------------ 删除链路


def _append(
    conn,
    key: str,
    *,
    tenant: str = TENANT,
    site: str = SITE,
    day: int = 1,
    resolved: bool = True,
) -> str:
    return str(
        append_event(
            conn,
            EventInput(
                tenant_id=tenant,
                site_id=site,
                asset_id="GV-01",
                occurred_at=datetime(2025, 5, day, tzinfo=timezone.utc),
                raw_text="压力不足，更换密封组件后正常。",
                structured={
                    "asset_model": "X-200",
                    "batch": "B2024Q3",
                    "fault_code": "E1042",
                    "actions": ["replace-seal-kit"],
                },
                outcome={"resolved": resolved, "duration_min": 30, "parts": []},
                idempotency_key=key,
            ),
            actor="pytest",
        )
    )


def test_purge_clears_every_derived_layer(conn):
    from mmem.pipeline.runner import PipelineRunner

    event_id = _append(conn, f"gov-{uuid.uuid4()}")
    PipelineRunner(conn, TENANT).run_all()

    before = conn.execute(
        "select count(*) from experience where source_event_id = %s::uuid", (event_id,)
    ).fetchone()[0]
    assert before >= 1

    report = purge_event(conn, _principal(ADMIN), event_id=event_id, reason="测试删除")

    assert report.levels["experience"] >= 1
    assert report.levels["event_redacted"] == 1
    assert report.levels["doc_chunk"] >= 0

    for table, column in [
        ("experience", "source_event_id"),
        ("extraction", "event_id"),
        ("doc_chunk", "event_id"),
    ]:
        left = conn.execute(
            f"select count(*) from {table} where {column} = %s::uuid", (event_id,)
        ).fetchone()[0]
        assert left == 0, f"{table} 未清理干净"

    tomb = conn.execute(
        "select cascade from tombstone where target_id = %s order by tombstone_id desc limit 1",
        (event_id,),
    ).fetchone()
    assert tomb is not None and tomb[0]["event_redacted"] == 1


def test_purge_is_scoped_to_site(conn):
    event_id = _append(conn, f"gov-site-{uuid.uuid4()}")
    with pytest.raises(ScopeViolation):
        purge_event(
            conn, _principal(ADMIN, site="S2"), event_id=event_id, reason="越界删除"
        )
    conn.rollback()


def test_purge_removes_update_path_evidence(conn):
    """更新路径的证据挂在别的经验上，删除时必须显式清理并重算置信度。"""
    from mmem.pipeline.runner import PipelineRunner

    tenant = f"test_purge_upd_{uuid.uuid4().hex[:8]}"
    ensure_tenant(conn, tenant)

    _append(conn, f"upd-a-{uuid.uuid4()}", tenant=tenant, day=1, resolved=True)
    PipelineRunner(conn, tenant).run_all()
    event_b = _append(conn, f"upd-b-{uuid.uuid4()}", tenant=tenant, day=2, resolved=False)
    PipelineRunner(conn, tenant).run_all()

    experience_id = conn.execute(
        "select experience_id::text from experience where tenant_id = %s", (tenant,)
    ).fetchone()[0]
    assert (
        conn.execute(
            "select count(*) from experience_outcome where event_id = %s::uuid", (event_b,)
        ).fetchone()[0]
        == 1
    )

    report = purge_event(
        conn,
        Principal(tenant_id=tenant, site_id=SITE, actor="admin-1", role=ADMIN),
        event_id=event_b,
        reason="删除更新证据",
    )

    assert report.levels["experience_outcome"] >= 1
    assert (
        conn.execute(
            "select count(*) from experience_outcome where event_id = %s::uuid", (event_b,)
        ).fetchone()[0]
        == 0
    ), "更新路径的证据必须显式删除"

    row = conn.execute(
        "select count(*), max(confidence) from experience where experience_id = %s",
        (experience_id,),
    ).fetchone()
    assert row[0] == 1, "更新路径的经验本体不应被删除"
    assert float(row[1]) == pytest.approx(0.6, abs=0.001), "删掉失败证据后应按剩余成功重算"


# ------------------------------------------------------------------ 裁决


def test_engineer_cannot_arbitrate(conn):
    with pytest.raises(PermissionDenied):
        resolve_dispute(conn, _principal(ENGINEER), experience_id=str(uuid.uuid4()), uphold=True)
    conn.rollback()
