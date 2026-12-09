"""报表：站点概览、经验明细、经验导出。

只读报表归服务经理（report 权限），导出归管理员（export 权限）——
导出会把数据带出系统，因此不跟只读报表共用同一个权限位。
两者都只作用于主体自己的站点，跨租户或跨站点直接拒绝并记审计。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.governance.authz import (  # noqa: E402
    ROLES,
    PermissionDenied,
    Principal,
    ScopeViolation,
)
from mmem.reports.service import (  # noqa: E402
    EXPERIENCE_STATUSES,
    ExperienceRow,
    SiteSummary,
    export_experiences,
    list_experiences,
    site_summary,
)
from mmem.retrieval.contract import CONFIDENCE_FLOOR  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _print_summary(summary: SiteSummary) -> None:
    exp = summary.experiences
    out = summary.outcomes
    print(f"站点 {summary.site_id}　租户 {summary.tenant_id}")
    print(f"  事件 {summary.events} 条")
    print(
        f"  经验 {summary.experience_total} 条："
        f"在效 {exp['active']} / 争议 {exp['disputed']} / 已取代 {exp['superseded']} / "
        f"变更失效 {exp['invalidated']} / 已撤回 {exp['retracted']}"
    )
    print(
        f"  证据 {sum(out.values())} 条："
        f"闭环 {out['resolved']} / 未闭环 {out['unresolved']} / 返修 {out['rework']}"
    )
    print(
        f"  置信度：≥ {CONFIDENCE_FLOOR:.2f} {summary.confident} 条　"
        f"< {CONFIDENCE_FLOOR:.2f} {summary.needs_check} 条（只统计在效与争议）"
    )
    if summary.review_open:
        detail = " / ".join(f"{kind} {count}" for kind, count in summary.review_open.items() if count)
        print(f"  待复核 {sum(summary.review_open.values())} 条（{detail}）")
    else:
        print("  待复核 0 条")
    signals = summary.change_signals
    print(
        f"  变更信号 {sum(signals.values())} 条："
        f"已应用 {signals['applied']} / 待确认 {signals['detected']} / 已驳回 {signals['dismissed']}"
    )
    print("\n口径：以上均为当前库内实测计数，不推算、不补估算值；不构成效果结论。")


def _print_rows(rows: list[ExperienceRow], site: str) -> None:
    print(f"经验明细：站点 {site}，显示 {len(rows)} 条")
    for row in rows:
        condition = "/".join(
            part for part in (row.asset_model, row.batch, row.fault_code) if part
        )
        valid_to = f" 至 {row.valid_to:%Y-%m-%d}" if row.valid_to else ""
        print(
            f"  {row.experience_id[:8]}  {row.action_name}  [{condition or '条件未摊平'}]  "
            f"{row.status}  置信 {row.confidence:.2f}  "
            f"证据 {row.evidence_total}（成功 {row.evidence_resolved} / 失败 {row.evidence_failed}）  "
            f"自 {row.valid_from:%Y-%m-%d}{valid_to}"
        )
    if not rows:
        print("  （没有符合条件的经验）")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["summary", "experiences", "export"])
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--site", default="S1")
    parser.add_argument(
        "--role",
        default=None,
        choices=list(ROLES),
        help="缺省：summary/experiences 用 manager，export 用 admin",
    )
    parser.add_argument("--actor", default=None)
    parser.add_argument("--status", default=None, choices=EXPERIENCE_STATUSES)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--out", type=Path, default=None, help="导出文件路径")
    parser.add_argument("--format", default="csv", choices=["csv", "jsonl"])
    args = parser.parse_args()

    role = args.role or ("admin" if args.action == "export" else "manager")
    principal = Principal(
        tenant_id=args.tenant,
        site_id=args.site,
        actor=args.actor or role,
        role=role,
    )

    try:
        with session() as conn:
            if args.action == "summary":
                _print_summary(site_summary(conn, principal))
            elif args.action == "experiences":
                _print_rows(
                    list_experiences(conn, principal, status=args.status, limit=args.limit),
                    args.site,
                )
            else:
                out = args.out or ROOT / "reports" / f"experiences_{args.site}.{args.format}"
                report = export_experiences(
                    conn, principal, out, status=args.status, fmt=args.format
                )
                print(
                    f"已导出 {report.rows} 条经验到 {report.path}"
                    f"（格式 {report.format}，站点 {report.site_id}）"
                )
                print("导出记录已写入审计：report.export")
    except (PermissionDenied, ScopeViolation) as exc:
        print(f"拒绝：{exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
