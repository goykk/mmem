"""W8 验收口径：Top-3 可用率与动作命中率。

可用率 = Top-3 中至少有一条落在"可直接参考"的比例（计划书 G1 的口径）。
命中率 = "可直接参考"里包含期望动作的比例（更严，衡量答得对不对而不只是有没有）。

样本是 datasets/demo 合成集，数字只说明链路通了，不能作为效果结论。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.eval.datasets import load_transfer  # noqa: E402
from mmem.eval.metrics import accuracy  # noqa: E402
from mmem.governance.authz import ENGINEER, Principal  # noqa: E402
from mmem.retrieval.service import direct_hit, has_any_direct, search  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--top-n", type=int, default=3)
    args = parser.parse_args()

    tasks = load_transfer()
    with session() as conn:
        if args.as_of:
            as_of = datetime.fromisoformat(args.as_of)
        else:
            # 缺省用"语料最后一条工单的次日"：拿今天的真实时间去问 2026 年的系统，
            # 所有经验都会因衰减被判为陈旧，那个 0% 说明不了任何问题。
            latest = conn.execute(
                "select max(occurred_at) from event where tenant_id = %s and tombstoned_at is null",
                (args.tenant,),
            ).fetchone()[0]
            as_of = latest + timedelta(days=1) if latest else datetime.now(timezone.utc)

    usable: list[bool] = []
    hits: list[bool] = []
    empty = 0

    with session() as conn:
        for task in tasks:
            context = {
                "asset_model": task.asset_model,
                "batch": task.batch,
                "fault_code": task.fault_code,
            }
            principal = Principal(
                tenant_id=args.tenant, site_id=task.site, actor="eval", role=ENGINEER
            )
            result = search(
                conn,
                principal=principal,
                context=context,
                query_text=task.query,
                as_of=as_of,
                top_n=args.top_n,
            )
            if result.total_shown == 0:
                empty += 1
            usable.append(has_any_direct(result))
            hits.append(direct_hit(result, task.expected_action))

    print(f"任务数：{len(tasks)}　时点：{as_of:%Y-%m-%d}")
    print(f"  无候选：{empty}")
    print(f"  Top-{args.top_n} 可用率：{accuracy(usable):.1%}")
    print(f"  Top-{args.top_n} 动作命中率：{accuracy(hits):.1%}")
    print("说明：合成样例 + 离线向量化，仅用于验证链路，不作为效果结论。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
