"""清空派生层，保留不可变的原始事件与实体词典。

只清 tenant 维度内的派生表；event 表不动（触发器也不允许动）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.maintenance import reset_derived  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    args = parser.parse_args()

    with session() as conn:
        counts = reset_derived(conn, args.tenant)

    for name, count in counts.items():
        print(f"{name}: 清除 {count} 行")
    print("原始事件与实体词典保持不变，可直接重跑 run_pipeline.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
