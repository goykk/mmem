"""删除一条工单及其全部派生数据，逐级打印清理行数。

用于端到端验证：跑完能看到每一层到底删了多少，而不是只知道"删了"。
"""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.governance.authz import ADMIN, ENGINEER, Principal  # noqa: E402
from mmem.governance.deletion import purge_event  # noqa: E402

LEVEL_LABEL = {
    "conflict_pair": "冲突对",
    "experience": "经验",
    "experience_outcome": "结果证据",
    "candidate_match": "候选匹配",
    "extraction": "抽取结果",
    "doc_chunk": "检索切片",
    "review_queue": "人工队列",
    "event_redacted": "事件脱敏",
}


def _self_test(args) -> int:
    """自己造一条工单、跑完管线、再删掉，验证每一级都清干净。"""
    from datetime import datetime, timezone

    from mmem.ingest.events import EventInput, append_event, ensure_tenant
    from mmem.pipeline.extract import load_events
    from mmem.pipeline.runner import PipelineRunner

    tenant = "purge_demo"
    with session() as conn:
        ensure_tenant(conn, tenant)
        event_id = str(
            append_event(
                conn,
                EventInput(
                    tenant_id=tenant,
                    site_id=args.site,
                    asset_id="PT-01",
                    occurred_at=datetime(2025, 5, 1, tzinfo=timezone.utc),
                    raw_text="删除链路自检工单：压力不足，更换密封组件后正常。",
                    structured={
                        "asset_model": "X-200",
                        "batch": "B2024Q3",
                        "fault_code": "E1042",
                        "actions": ["replace-seal-kit"],
                    },
                    outcome={"resolved": True, "duration_min": 30, "parts": []},
                    idempotency_key=f"purge-selftest-{uuid.uuid4()}",
                ),
                actor="self-test",
            )
        )
        runner = PipelineRunner(conn, tenant)
        for record in load_events(conn, tenant):
            runner.run_event(record)

    print(f"已造一条工单 {event_id[:8]} 并跑完管线，先用错误站点尝试删除：")
    with session() as conn:
        wrong = Principal(tenant_id=tenant, site_id="S2", actor="admin-1", role=ADMIN)
        try:
            purge_event(conn, wrong, event_id=event_id, reason="越界测试")
        except Exception as exc:
            print(f"  拒绝：{type(exc).__name__}: {exc}")

    with session() as conn:
        principal = Principal(
            tenant_id=tenant, site_id=args.site, actor="admin-1", role=ADMIN
        )
        report = purge_event(conn, principal, event_id=event_id, reason="自检删除")

    print("正确站点下逐级清理结果：")
    for level, count in report.levels.items():
        print(f"  {LEVEL_LABEL.get(level, level)}：{count} 行")
    print(f"  合计：{report.total}")

    with session() as conn:
        left = conn.execute(
            """
            select (select count(*) from extraction where event_id = %s::uuid)
                 + (select count(*) from experience where source_event_id = %s::uuid)
                 + (select count(*) from doc_chunk where event_id = %s::uuid)
            """,
            (event_id, event_id, event_id),
        ).fetchone()[0]
    print(f"残留派生行：{left}（应为 0）")
    return 0 if left == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--site", default="S1")
    parser.add_argument("--event", default=None, help="事件 ID（支持前缀）")
    parser.add_argument("--role", default=ADMIN, choices=["engineer", "expert", "admin"])
    parser.add_argument("--reason", default="用户请求删除")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="自建一条临时工单并删掉，用于端到端验证，不影响 demo 语料",
    )
    args = parser.parse_args()

    if args.self_test:
        return _self_test(args)

    if not args.event:
        parser.error("需要 --event 或 --self-test")

    with session() as conn:
        row = conn.execute(
            "select event_id::text from event where tenant_id = %s and event_id::text like %s",
            (args.tenant, args.event + "%"),
        ).fetchone()
        if row is None:
            print(f"未找到事件：{args.event}")
            return 1
        event_id = row[0]

        principal = Principal(
            tenant_id=args.tenant, site_id=args.site, actor=f"{args.role}-1", role=args.role
        )
        try:
            report = purge_event(conn, principal, event_id=event_id, reason=args.reason)
        except Exception as exc:  # 越权与跨域都以异常形式返回
            print(f"拒绝：{type(exc).__name__}: {exc}")
            return 2

    print(f"事件 {event_id[:8]} 已按删除请求处理：")
    for level, count in report.levels.items():
        print(f"  {LEVEL_LABEL.get(level, level)}：{count} 行")
    print(f"  合计：{report.total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
