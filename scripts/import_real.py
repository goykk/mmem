"""导入 A 档真实工单（JSONL 或 CSV）。

先校验再入库。被拒的行逐条给原因，并写一份 .rejects.jsonl 供人工处理。
真实数据不可能一次干净，所以这个脚本的重点不是"导入成功"，而是"说清楚哪些没进来、为什么"。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.ingest.events import ensure_tenant  # noqa: E402
from mmem.ingest.real import FIELD_SPEC, REQUIRED, import_rows  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path, help="工单文件（.jsonl 或 .csv）")
    parser.add_argument("--tenant", default="atier")
    parser.add_argument("--dry-run", action="store_true", help="只校验不入库")
    parser.add_argument("--min-completion", type=float, default=0.95, help="必填字段完整率门槛")
    args = parser.parse_args()

    if not args.path.exists():
        print(f"文件不存在：{args.path}")
        return 1

    with session() as conn:
        ensure_tenant(conn, args.tenant)
        report = import_rows(
            conn,
            args.path,
            tenant_id=args.tenant,
            dry_run=args.dry_run,
            min_completion=args.min_completion,
        )

    print(f"来源：{args.path.name}")
    print(f"总行数：{report.total}　可入库：{report.accepted}　拒收：{report.rejected}")
    print(f"必填字段完整率：{report.completion_rate:.1%}（门槛 {args.min_completion:.0%}）")

    print("\n字段缺失统计：")
    for name in FIELD_SPEC:
        missing = report.total - report.field_present.get(name, 0)
        if missing:
            print(f"  {name:14}缺 {missing} 行")

    if report.issues:
        print(f"\n拒收明细（前 10 条，完整清单见 "
              f"{report.rejects_path.name if report.rejects_path else '—'}）：")
        for issue in report.issues[:10]:
            reason = "；".join(issue.reasons) if issue.reasons else ""
            pii = f"；含个人信息 {issue.pii}" if issue.pii else ""
            print(f"  第 {issue.line} 行 {issue.ticket_id}　{reason}{pii}")

    if report.blocked:
        print(f"\n{report.blocked}。补齐 {'、'.join(REQUIRED)} 后重试。")
        return 2

    if report.accepted == 0:
        print("\n没有可入库的行，未写入。")
        return 2

    if args.dry_run:
        print("\n（dry-run，未写入）")
    else:
        print(f"\n已入库到租户 {args.tenant}。下一步：python scripts/run_pipeline.py --tenant "
              f"{args.tenant}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
