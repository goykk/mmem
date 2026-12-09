"""检索：给定设备条件，返回分档候选与证据链。"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.governance.authz import ENGINEER, Principal  # noqa: E402
from mmem.retrieval.contract import TIER_ORDER  # noqa: E402
from mmem.retrieval.service import Candidate, search  # noqa: E402


def _print_candidate(index: int, candidate: Candidate) -> None:
    flag = ""
    if candidate.needs_confirmation:
        flag = "　⚠ 需人工确认"
    print(f"  {index}. {' → '.join(candidate.action_sequence)}　评分 {candidate.score:.3f}{flag}")
    print(f"     {candidate.human_confidence}")
    print(
        f"     匹配 {candidate.match_ratio:.0%} · 置信 {candidate.confidence:.2f} · "
        f"时效 {candidate.recency:.2f} · 证据 {candidate.evidence_strength:.2f}"
    )
    for item in candidate.evidence_chain:
        text = item.text if len(item.text) <= 34 else item.text[:34] + "…"
        print(
            f"     · {item.event_id[:8]} {item.occurred_at:%Y-%m-%d} "
            f"{item.asset_id} {item.result_label} · {text}"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--site", default="S1", help="站点作用域，越界会被拒绝并记审计")
    parser.add_argument("--role", default=ENGINEER, choices=["engineer", "expert", "manager", "admin"])
    parser.add_argument("--asset-model", required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--fault-code", required=True)
    parser.add_argument("--query", default="", help="补充现象描述，用于语义相似度")
    parser.add_argument("--as-of", default=None, help="ISO 时间；缺省为当前时间")
    parser.add_argument("--top-n", type=int, default=3)
    args = parser.parse_args()

    context = {
        "asset_model": args.asset_model,
        "batch": args.batch,
        "fault_code": args.fault_code,
    }
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else datetime.now(timezone.utc)

    with session() as conn:
        principal = Principal(
            tenant_id=args.tenant, site_id=args.site, actor=args.role, role=args.role
        )
        result = search(
            conn,
            principal=principal,
            context=context,
            query_text=args.query,
            as_of=as_of,
            top_n=args.top_n,
        )

    print(f"条件：{args.asset_model} / {args.batch} / {args.fault_code}　问：{as_of:%Y-%m-%d}")
    if result.total_shown == 0:
        print("  没有符合条件的经验。")
        return 0

    index = 0
    for tier in TIER_ORDER:
        items = result.groups[tier]
        if not items:
            continue
        print(f"\n【{tier}】")
        for candidate in items:
            index += 1
            _print_candidate(index, candidate)

    if result.folded:
        print(f"\n（另有 {result.folded} 条低分候选已折叠）")
    for note in result.notes:
        print(f"! {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
