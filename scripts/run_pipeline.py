"""跑写入管线：抽取 → 对齐 → 候选检索，并打印每一类的去向与兜底统计。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.pipeline.runner import PipelineRunner  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    with session() as conn:
        runner = PipelineRunner(conn, args.tenant)
        stats = runner.run_all(limit=args.limit)

        rows = conn.execute(
            """
            select kind, count(*) from review_queue
            where tenant_id = %s and status = 'open'
            group by kind order by kind
            """,
            (args.tenant,),
        ).fetchall()
        traces = conn.execute(
            """
            select stage, status, count(*) from pipeline_trace
            where tenant_id = %s group by stage, status order by stage, status
            """,
            (args.tenant,),
        ).fetchall()

    print(f"事件总数：{stats['events']}")
    print(f"  抽取成功：{stats['ok']}")
    print(f"  落人工队列：{stats['needs_human']}")
    print(f"  新建候选实体：{stats['entity_candidates']}")
    print(f"  无历史对照：{stats['no_history']}")
    decisions = {k.replace("decision_", ""): v for k, v in stats.items() if k.startswith("decision_")}
    if decisions:
        print("冲突判定：")
        for name, count in sorted(decisions.items()):
            print(f"  {name}: {count}")
    if rows:
        print("待人工项：")
        for kind, count in rows:
            print(f"  {kind}: {count}")
    print("轨迹：")
    for stage, status, count in traces:
        print(f"  {stage}/{status}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
