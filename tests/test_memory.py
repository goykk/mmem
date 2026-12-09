from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.ingest.events import EventInput, append_event, ensure_tenant
from mmem.memory.temporal import resolve_at
from mmem.pipeline.runner import PipelineRunner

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


def test_as_of_before_supersede_returns_old_conclusion(scenario, conn):
    hits = resolve_at(
        conn,
        tenant_id=TENANT,
        context=BASE,
        as_of=datetime(2025, 6, 2, 12, 0, tzinfo=timezone.utc),
    )
    assert [h.action_sequence[0] for h in hits] == ["act-a"]


def test_as_of_after_supersede_returns_new_conclusion(scenario, conn):
    hits = resolve_at(
        conn,
        tenant_id=TENANT,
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
