"""问一条经验：给定设备条件与时间点，返回当时／现在该用哪个动作。

这是 W7 的验收动作——同一个问题，换一个 as_of 就应该得到不同答案。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.memory.temporal import resolve_at  # noqa: E402

STATUS_LABEL = {
    "active": "在效",
    "disputed": "争议中",
    "superseded": "已被取代",
    "retracted": "已撤回",
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--asset-model", required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--fault-code", required=True)
    parser.add_argument("--as-of", required=True, help="ISO 时间，例如 2025-03-01T00:00:00+08:00")
    args = parser.parse_args()

    as_of = datetime.fromisoformat(args.as_of)
    context = {
        "asset_model": args.asset_model,
        "batch": args.batch,
        "fault_code": args.fault_code,
    }

    with session() as conn:
        hits = resolve_at(conn, tenant_id=args.tenant, context=context, as_of=as_of)

    if not hits:
        print(f"{as_of.date()} 时点上没有可用的经验（可能尚未发生，或已被取代）。")
        return 0

    print(f"条件：{args.asset_model} / {args.batch} / {args.fault_code}　问：{as_of.date()}")
    for hit in hits:
        actions = " → ".join(hit.action_sequence)
        window = f"{hit.valid_from:%Y-%m-%d} 起"
        if hit.valid_to is not None:
            window = f"{hit.valid_from:%Y-%m-%d} → {hit.valid_to:%Y-%m-%d}"
        now_state = STATUS_LABEL.get(hit.status, hit.status)
        line = f"  {actions}　有效 {window}　当前状态：{now_state}"
        if hit.opposed:
            line += f"　另有 {hit.opposed} 条相反记录"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
