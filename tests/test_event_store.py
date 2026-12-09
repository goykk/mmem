from __future__ import annotations

import uuid
from datetime import datetime, timezone

import psycopg
import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.ingest.events import EventInput, append_event, ensure_tenant

TENANT = "test_iso"


@pytest.fixture(scope="module")
def conn():
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过写入约束测试")
    apply_schema()
    with session() as c:
        yield c


def _event(key: str) -> EventInput:
    return EventInput(
        tenant_id=TENANT,
        site_id="S9",
        asset_id="TEST-01",
        occurred_at=datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc),
        raw_text="测试工单：压力不足",
        structured={"fault_code": "E1042"},
        outcome={"resolved": True},
        idempotency_key=key,
    )


def test_idempotency_key_prevents_duplicate_events(conn):
    ensure_tenant(conn, TENANT)
    key = f"iso-{uuid.uuid4()}"
    first = append_event(conn, _event(key), actor="pytest")
    second = append_event(conn, _event(key), actor="pytest")
    assert first == second


def test_event_content_is_immutable(conn):
    ensure_tenant(conn, TENANT)
    event_id = append_event(conn, _event(f"imm-{uuid.uuid4()}"), actor="pytest")
    with pytest.raises(psycopg.errors.RestrictViolation, match="EVENT_APPEND_ONLY"):
        conn.execute("update event set raw_text = '被改写' where event_id = %s", (event_id,))
    conn.rollback()


def test_event_cannot_be_deleted_physically(conn):
    ensure_tenant(conn, TENANT)
    event_id = append_event(conn, _event(f"del-{uuid.uuid4()}"), actor="pytest")
    with pytest.raises(psycopg.errors.RestrictViolation, match="EVENT_APPEND_ONLY"):
        conn.execute("delete from event where event_id = %s", (event_id,))
    conn.rollback()


def test_deletion_chain_writes_tombstone_and_cascades(conn):
    from mmem.governance.authz import ADMIN, Principal
    from mmem.governance.deletion import purge_event

    ensure_tenant(conn, TENANT)
    event_id = append_event(conn, _event(f"cas-{uuid.uuid4()}"), actor="pytest")
    conn.execute(
        """
        insert into doc_chunk (chunk_id, tenant_id, event_id, ordinal, text, embedding, char_count)
        values (%s, %s, %s, 0, '派生切片', %s::vector, 4)
        """,
        (uuid.uuid4(), TENANT, event_id, "[" + ",".join(["0.0"] * 1024) + "]"),
    )

    report = purge_event(
        conn,
        Principal(tenant_id=TENANT, site_id="S9", actor="pytest", role=ADMIN),
        event_id=str(event_id),
        reason="回归测试",
    )

    assert report.levels["doc_chunk"] == 1
    assert report.levels["event_redacted"] == 1

    row = conn.execute(
        "select raw_text, tombstoned_at, redacted_at from event where event_id = %s", (event_id,)
    ).fetchone()
    assert row[0] == "[内容已按删除请求脱敏]"
    assert row[1] is not None and row[2] is not None

    remaining = conn.execute(
        "select count(*) from doc_chunk where event_id = %s", (event_id,)
    ).fetchone()[0]
    assert remaining == 0


def test_redaction_cannot_be_used_to_rewrite_history(conn):
    """脱敏必须真的改写内容，不能借这个口子偷偷修订原文。"""
    ensure_tenant(conn, TENANT)
    event_id = append_event(conn, _event(f"red-{uuid.uuid4()}"), actor="pytest")
    with pytest.raises(psycopg.errors.RestrictViolation, match="EVENT_REDACTION_NOOP"):
        conn.execute("update event set redacted_at = now() where event_id = %s", (event_id,))
    conn.rollback()


def test_redaction_cannot_change_immutable_columns(conn):
    """同一条脱敏 UPDATE 也不能顺手改站点、时间或幂等键。"""
    ensure_tenant(conn, TENANT)
    event_id = append_event(conn, _event(f"red-col-{uuid.uuid4()}"), actor="pytest")
    with pytest.raises(psycopg.errors.RestrictViolation, match="EVENT_APPEND_ONLY"):
        conn.execute(
            """
            update event
            set raw_text = '[内容已按删除请求脱敏]', structured = '{}'::jsonb,
                outcome = '{}'::jsonb, redacted_at = now(), site_id = 'S8'
            where event_id = %s
            """,
            (event_id,),
        )
    conn.rollback()
