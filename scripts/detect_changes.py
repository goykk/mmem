"""检测行为断点并批量置失效。

在没有工程变更单据的情况下，用"同一动作连续成功 → 连续失败"的时间点
近似一次变更，把该点之前的同域经验置失效并送人工复核。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.memory.change import apply_signals, detect  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--min-successes", type=int, default=2)
    parser.add_argument("--min-failures", type=int, default=2)
    parser.add_argument("--dry-run", action="store_true", help="只检测不写入")
    args = parser.parse_args()

    with session() as conn:
        signals = detect(
            conn, args.tenant, min_successes=args.min_successes, min_failures=args.min_failures
        )
        if not signals:
            print("未检测到行为断点。")
            return 0

        print(f"检测到 {len(signals)} 个疑似变更点：")
        for signal in signals:
            print(
                f"  {signal.site_id} {signal.asset_model}/{signal.fault_code} {signal.action_name}"
                f"　断点 {signal.change_at:%Y-%m-%d}"
                f"　此前连续成功 {signal.successes_before} 次"
                f"　此后连续失败 {signal.failures_after} 次"
            )
        if args.dry_run:
            print("（dry-run，未写入）")
            return 0

        affected = apply_signals(conn, signals)
    print(f"已置失效经验：{affected} 条，并生成待复核清单。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
