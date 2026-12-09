from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.ingest.events import EventInput, append_event, ensure_tenant
from mmem.pipeline.align import entity_id_for
from mmem.pipeline.runner import PipelineRunner

# 事件表禁止删除，测试用一个一次性租户，避免跨次运行互相污染
TENANT = f"test_pipe_{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module")
def conn():
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过管线端到端测试")
    apply_schema()
    with session() as c:
        ensure_tenant(c, TENANT)
        for entity_type, name in [
            ("asset_model", "X-200"),
            ("fault_code", "E1042"),
            ("action", "replace-seal-kit"),
        ]:
            c.execute(
                """
                insert into entity (entity_id, tenant_id, entity_type, canonical_name, status)
                values (%s, %s, %s, %s, 'confirmed')
                on conflict (tenant_id, entity_type, canonical_name) do nothing
                """,
                (entity_id_for(TENANT, entity_type, name), TENANT, entity_type, name),
            )
        yield c


def _append(conn, suffix: str, day: int, actions: list[str], resolved: bool):
    return append_event(
        conn,
        EventInput(
            tenant_id=TENANT,
            site_id="S9",
            asset_id="TP-01",
            occurred_at=datetime(2025, 3, day, 9, 0, tzinfo=timezone.utc),
            raw_text=f"液压压力不足，保压掉压（{suffix}）",
            structured={
                "asset_model": "X-200",
                "batch": "B2024Q3",
                "fault_code": "E1042",
                "actions": actions,
            },
            outcome={"resolved": resolved, "duration_min": 40, "parts": []},
            idempotency_key=f"pipe-{suffix}",
        ),
        actor="pytest",
    )


def test_pipeline_marks_no_history_then_finds_candidates(conn):
    _append(conn, "a", 1, ["replace-seal-kit"], True)
    _append(conn, "b", 2, ["replace-seal-kit"], False)

    stats = PipelineRunner(conn, TENANT).run_all()
    assert stats["events"] == 2
    assert stats["ok"] == 2
    assert stats["no_history"] == 1, "最早一条无历史对照，第二条应召回历史"

    rows = conn.execute(
        """
        select has_history, match_key from extraction
        where tenant_id = %s order by extracted_at
        """,
        (TENANT,),
    ).fetchall()
    assert rows[0][0] is False
    assert rows[1][0] is True
    assert all(r[1].endswith("|" + entity_id_for(TENANT, "fault_code", "E1042")) for r in rows)

    matches = conn.execute(
        "select count(*) from candidate_match where tenant_id = %s", (TENANT,)
    ).fetchone()[0]
    assert matches >= 1


def test_unknown_action_creates_candidate_and_review_item(conn):
    _append(conn, "c", 3, ["polish-spindle"], True)
    PipelineRunner(conn, TENANT).run_all()

    created = conn.execute(
        "select status from entity where tenant_id = %s and canonical_name = 'polish-spindle'",
        (TENANT,),
    ).fetchone()
    assert created is not None and created[0] == "candidate"

    queued = conn.execute(
        "select count(*) from review_queue where tenant_id = %s and kind = 'entity_candidate'",
        (TENANT,),
    ).fetchone()[0]
    assert queued >= 1


def test_replay_is_idempotent(conn):
    before = conn.execute(
        "select count(*) from candidate_match where tenant_id = %s", (TENANT,)
    ).fetchone()[0]
    PipelineRunner(conn, TENANT).run_all()
    after = conn.execute(
        "select count(*) from candidate_match where tenant_id = %s", (TENANT,)
    ).fetchone()[0]
    assert before == after

    attempts = conn.execute(
        "select min(attempts) from extraction where tenant_id = %s", (TENANT,)
    ).fetchone()[0]
    assert attempts >= 2, "重跑应累加 attempts，而不是新增抽取记录"


def test_bad_event_lands_in_human_queue(conn):
    event_id = append_event(
        conn,
        EventInput(
            tenant_id=TENANT,
            site_id="S9",
            asset_id="TP-02",
            occurred_at=datetime(2025, 4, 1, 9, 0, tzinfo=timezone.utc),
            raw_text="现场反馈异常，未记录故障码",
            structured={"actions": []},
            outcome={},
            idempotency_key=f"pipe-bad-{uuid.uuid4()}",
        ),
        actor="pytest",
    )
    PipelineRunner(conn, TENANT).run_all()

    status = conn.execute(
        "select status from extraction where event_id = %s", (event_id,)
    ).fetchone()
    assert status[0] == "needs_human"

    queued = conn.execute(
        """
        select count(*) from review_queue
        where tenant_id = %s and kind = 'extraction_schema' and ref_id = %s
        """,
        (TENANT, str(event_id)),
    ).fetchone()[0]
    assert queued == 1
