from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.governance.authz import ENGINEER, MANAGER, PermissionDenied, Principal
from mmem.ingest.events import EventInput, append_event, ensure_tenant
from mmem.memory.temporal import resolve_at
from mmem.pipeline.align import entity_id_for
from mmem.pipeline.runner import PipelineRunner
from mmem.retrieval.service import search

TENANT = f"test_mem_{uuid.uuid4().hex[:8]}"

BASE = {"asset_model": "X-900", "batch": "B9", "fault_code": "E9001"}


def _append(conn, name: str, day: int, action: str, resolved: bool) -> None:
    append_event(
        conn,
        EventInput(
            tenant_id=TENANT,
            site_id="S9",
            asset_id="TX-01",
            occurred_at=datetime(2025, 6, day, 9, 0, tzinfo=timezone.utc),
            raw_text=f"压力不足，按 {action} 处置（{name}）",
            structured={**BASE, "actions": [action]},
            outcome={"resolved": resolved, "duration_min": 30, "parts": []},
            idempotency_key=f"mem-{name}",
        ),
        actor="pytest",
    )


@pytest.fixture(scope="module")
def scenario() -> str:
    """一次建好整条链：新增 → 更新 → 取代 → 争议。"""
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过双时间测试")
    apply_schema()
    with session() as conn:
        ensure_tenant(conn, TENANT)
        for name, day, action, resolved in [
            ("1", 1, "act-a", False),
            ("2", 2, "act-a", False),
            ("3", 3, "act-b", True),
            ("4", 4, "act-c", False),
        ]:
            _append(conn, name, day, action, resolved)
            PipelineRunner(conn, TENANT).run_all()
    return TENANT


@pytest.fixture
def conn():
    with session() as c:
        yield c


@pytest.fixture
def fresh_conn():
    """独立建表的连接，供不依赖模块级场景的回归测试使用。"""
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过写入回归测试")
    apply_schema()
    with session() as c:
        yield c


def _rows(conn):
    """返回 (动作名, 状态, valid_from, valid_to)。"""
    return conn.execute(
        """
        select action_sequence->>0, status, valid_from, valid_to
        from experience where tenant_id = %s order by valid_from
        """,
        (TENANT,),
    ).fetchall()


def test_version_chain(scenario, conn):
    rows = _rows(conn)
    # act-a 两次同条件同动作合并为一条，act-b 取代它，act-c 与之争议
    assert [r[0] for r in rows] == ["act-a", "act-b", "act-c"]
    statuses = {r[0]: r[1] for r in rows}
    assert statuses["act-a"] == "superseded"
    assert rows[0][3] is not None, "被取代的条目必须有失效时间"
    assert statuses["act-b"] == "disputed"
    assert statuses["act-c"] == "disputed"


def test_update_appends_evidence_instead_of_new_version(scenario, conn):
    evidence = conn.execute(
        """
        select count(*) from experience_outcome
        where experience_id = (select experience_id from experience
                               where tenant_id = %s and action_sequence->>0 = 'act-a')
        """,
        (TENANT,),
    ).fetchone()[0]
    assert evidence == 2, "同条件同动作的第二次处置应作为证据追加，而不是新版本"


def _reader_principal() -> Principal:
    return Principal(tenant_id=TENANT, site_id="S9", actor="pytest", role=ENGINEER)


def test_resolve_at_requires_search_permission(scenario, conn):
    """权限检查在 resolve_at 内部，调用方无法绕过。"""
    manager = Principal(tenant_id=TENANT, site_id="S9", actor="mgr", role=MANAGER)
    with pytest.raises(PermissionDenied):
        resolve_at(
            conn,
            principal=manager,
            context=BASE,
            as_of=datetime(2025, 6, 2, tzinfo=timezone.utc),
        )
    conn.rollback()


def test_as_of_before_supersede_returns_old_conclusion(scenario, conn):
    hits = resolve_at(
        conn,
        principal=_reader_principal(),
        context=BASE,
        as_of=datetime(2025, 6, 2, 12, 0, tzinfo=timezone.utc),
    )
    assert [h.action_sequence[0] for h in hits] == ["act-a"]


def test_as_of_after_supersede_returns_new_conclusion(scenario, conn):
    hits = resolve_at(
        conn,
        principal=_reader_principal(),
        context=BASE,
        as_of=datetime(2025, 7, 1, tzinfo=timezone.utc),
    )
    names = {h.action_sequence[0] for h in hits}
    assert "act-a" not in names, "被取代的版本不应在取代之后仍然出现"
    assert "act-b" in names

    act_b = [h for h in hits if h.action_sequence[0] == "act-b"][0]
    assert act_b.opposed >= 1, "应能提示另有相反记录"


def test_conflict_pairs_are_recorded(scenario, conn):
    rows = conn.execute(
        "select relation, count(*) from conflict_pair where tenant_id = %s group by relation",
        (TENANT,),
    ).fetchall()
    relations = {r[0]: r[1] for r in rows}
    assert relations.get("supersede", 0) >= 1
    assert relations.get("dispute", 0) >= 1


def test_audit_carries_rule_hit(scenario, conn):
    hits = conn.execute(
        """
        select count(*) from audit_log
        where tenant_id = %s and action like 'experience.%%' and rule_hit is not null
        """,
        (TENANT,),
    ).fetchone()[0]
    assert hits >= 3


def _append_site(conn, tenant: str, site: str, day: int, action: str, resolved: bool) -> None:
    append_event(
        conn,
        EventInput(
            tenant_id=tenant,
            site_id=site,
            asset_id=f"{site}-01",
            occurred_at=datetime(2025, 7, day, 9, 0, tzinfo=timezone.utc),
            raw_text=f"压力不足，按 {action} 处置",
            structured={
                "asset_model": "X-910",
                "batch": "B91",
                "fault_code": "E9101",
                "actions": [action],
            },
            outcome={"resolved": resolved, "duration_min": 30, "parts": []},
            idempotency_key=f"{tenant}-{site}-{day}",
        ),
        actor="pytest",
    )


def test_conflict_is_scoped_to_site(fresh_conn):
    """同条件跨站点不应互相取代：S2 的新做法不能改写 S1 的经验。"""
    tenant = f"test_scope_{uuid.uuid4().hex[:8]}"
    ensure_tenant(fresh_conn, tenant)

    _append_site(fresh_conn, tenant, "S1", 1, "act-old", False)
    PipelineRunner(fresh_conn, tenant).run_all()
    _append_site(fresh_conn, tenant, "S2", 2, "act-new", True)
    PipelineRunner(fresh_conn, tenant).run_all()

    rows = fresh_conn.execute(
        """
        select site_id, action_sequence->>0, status from experience
        where tenant_id = %s order by site_id
        """,
        (tenant,),
    ).fetchall()
    assert rows == [("S1", "act-old", "active"), ("S2", "act-new", "active")]

    pairs = fresh_conn.execute(
        "select count(*) from conflict_pair where tenant_id = %s", (tenant,)
    ).fetchone()[0]
    assert pairs == 0


def test_search_as_of_excludes_later_evidence(fresh_conn):
    """按过去时间点检索时，之后发生的失败不能计入置信度与证据链。"""
    tenant = f"test_asof_{uuid.uuid4().hex[:8]}"
    ensure_tenant(fresh_conn, tenant)

    _append_site(fresh_conn, tenant, "S5", 1, "act-asof", True)
    PipelineRunner(fresh_conn, tenant).run_all()
    _append_site(fresh_conn, tenant, "S5", 2, "act-asof", False)
    PipelineRunner(fresh_conn, tenant).run_all()

    result = search(
        fresh_conn,
        principal=Principal(
            tenant_id=tenant, site_id="S5", actor="pytest", role=ENGINEER
        ),
        context={"asset_model": "X-910", "batch": "B91", "fault_code": "E9101"},
        query_text="压力不足",
        as_of=datetime(2025, 7, 1, 12, 0, tzinfo=timezone.utc),
    )
    candidates = [c for items in result.groups.values() for c in items]
    assert candidates, "as_of 时点应能看到当时已生效的经验"

    candidate = candidates[0]
    assert candidate.confidence == pytest.approx(0.6, abs=0.001)
    assert "1 次成功" in candidate.human_confidence
    assert "未解决" not in candidate.human_confidence
    assert len(candidate.evidence_chain) == 1
    assert candidate.evidence_chain[0].result == "resolved"


def test_high_risk_action_is_recognised_through_alias(fresh_conn):
    """工单写中文别名时，高危动作的惩罚与强制确认不能丢。"""
    tenant = f"test_risk_{uuid.uuid4().hex[:8]}"
    ensure_tenant(fresh_conn, tenant)
    fresh_conn.execute(
        """
        insert into entity (
            entity_id, tenant_id, entity_type, canonical_name, aliases, status, risk_level
        ) values (%s, %s, 'action', 'replace-bearing', %s, 'confirmed', 'high')
        """,
        (entity_id_for(tenant, "action", "replace-bearing"), tenant, ["更换轴承"]),
    )

    append_event(
        fresh_conn,
        EventInput(
            tenant_id=tenant,
            site_id="S7",
            asset_id="S7-01",
            occurred_at=datetime(2025, 7, 3, 9, 0, tzinfo=timezone.utc),
            raw_text="主轴异响，拆检轴承磨损，更换轴承后运转平稳。",
            structured={
                "asset_model": "X-911",
                "batch": "B92",
                "fault_code": "E9102",
                "actions": ["更换轴承"],
            },
            outcome={"resolved": True, "duration_min": 45, "parts": []},
            idempotency_key=f"{tenant}-risk",
        ),
        actor="pytest",
    )
    PipelineRunner(fresh_conn, tenant).run_all()

    result = search(
        fresh_conn,
        principal=Principal(
            tenant_id=tenant, site_id="S7", actor="pytest", role=ENGINEER
        ),
        context={"asset_model": "X-911", "batch": "B92", "fault_code": "E9102"},
        query_text="轴承异响",
    )
    candidates = [c for items in result.groups.values() for c in items]
    assert candidates, "刚写入的经验应能被检索到"

    candidate = candidates[0]
    assert candidate.risk_high is True, "别名必须能命中高危动作"
    assert candidate.penalty == 0.15
    assert candidate.needs_confirmation is True
