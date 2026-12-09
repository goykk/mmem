from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.ingest.events import EventInput, append_event, ensure_tenant
from mmem.memory.change import apply_signals, detect
from mmem.pipeline.runner import PipelineRunner

TENANT = f"test_chg_{uuid.uuid4().hex[:8]}"
BASE = {"asset_model": "X-700", "batch": "B7", "fault_code": "E7001"}


@pytest.fixture
def conn():
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过变更检测测试")
    apply_schema()
    with session() as c:
        ensure_tenant(c, TENANT)
        yield c


def _append(conn, name: str, day: int, action: str, resolved: bool) -> None:
    append_event(
        conn,
        EventInput(
            tenant_id=TENANT,
            site_id="S7",
            asset_id="CH-01",
            occurred_at=datetime(2025, 3, day, 9, 0, tzinfo=timezone.utc),
            raw_text=f"压力不足，按 {action} 处置（{name}）",
            structured={**BASE, "actions": [action]},
            outcome={"resolved": resolved, "duration_min": 30, "parts": []},
            idempotency_key=f"chg-{name}",
        ),
        actor="pytest",
    )


def _build(conn, runs: list[tuple[str, str, bool]]) -> None:
    for index, (name, action, resolved) in enumerate(runs):
        _append(conn, name, index + 1, action, resolved)
    PipelineRunner(conn, TENANT).run_all()


def test_detect_finds_breakpoint(conn):
    _build(
        conn,
        [
            ("1", "act-old", True),
            ("2", "act-old", True),
            ("3", "act-old", True),
            ("4", "act-old", False),
            ("5", "act-old", False),
        ],
    )
    signals = detect(conn, TENANT)
    assert len(signals) == 1
    signal = signals[0]
    assert signal.action_name == "act-old"
    assert signal.successes_before == 3
    assert signal.failures_after == 2
    assert signal.change_at.day == 4


def test_no_signal_without_breakpoint(conn):
    """只有成功没有失败，就不该凭空造出一次变更。"""
    other = f"{TENANT}_clean"
    with session() as c:
        ensure_tenant(c, other)
        for index in range(4):
            append_event(
                c,
                EventInput(
                    tenant_id=other,
                    site_id="S7",
                    asset_id="CH-02",
                    occurred_at=datetime(2025, 4, index + 1, 9, 0, tzinfo=timezone.utc),
                    raw_text="压力不足，更换密封组件后正常。",
                    structured={**BASE, "actions": ["act-fine"]},
                    outcome={"resolved": True, "duration_min": 30, "parts": []},
                    idempotency_key=f"chg-clean-{index}",
                ),
                actor="pytest",
            )
        PipelineRunner(c, other).run_all()
        assert detect(c, other) == []


def test_apply_invalidates_only_prior_experience(conn):
    signals = detect(conn, TENANT)
    assert signals

    affected = apply_signals(conn, signals)
    assert affected >= 1

    rows = conn.execute(
        "select status, valid_to from experience where tenant_id = %s", (TENANT,)
    ).fetchall()
    invalidated = [r for r in rows if r[0] == "invalidated"]
    assert invalidated
    assert all(r[1] is not None for r in invalidated)

    queued = conn.execute(
        "select count(*) from review_queue where tenant_id = %s and kind = 'change_review'",
        (TENANT,),
    ).fetchone()[0]
    assert queued >= 1

    recorded = conn.execute(
        "select count(*) from change_signal where tenant_id = %s and status = 'applied'", (TENANT,)
    ).fetchone()[0]
    assert recorded >= 1


def test_apply_is_idempotent(conn):
    signals = detect(conn, TENANT)
    apply_signals(conn, signals)
    second = apply_signals(conn, signals)
    assert second == 0, "已经失效的经验不应被重复计数"
