"""半衰期校准：用实测存活时长对照计划书表 10 的初始值。

只输出观测与建议，不改配置。自动调参会让评估失去参照，
而且半衰期一旦随数据漂移，"上周的结论"就再也复现不出来了。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.memory.decay import calibrate  # noqa: E402

LABEL = {
    "device_param": "设备参数类",
    "fault_mode": "故障模式类",
    "field_tip": "现场技巧类",
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--min-samples", type=int, default=10, help="低于该样本数不给建议值")
    args = parser.parse_args()

    with session() as conn:
        rows = calibrate(conn, args.tenant, min_samples=args.min_samples)

    print(f"{'类别':12}{'样本':6}{'存活中位数(天)':16}{'当前半衰期':12}{'建议值'}")
    for row in rows:
        suggested = "样本不足" if row.suggested_half_life is None else f"{row.suggested_half_life}"
        median = "—" if row.median_lifetime_days is None else f"{row.median_lifetime_days}"
        print(
            f"{LABEL.get(row.decay_class, row.decay_class):12}"
            f"{row.samples:<6}{median:<16}{row.current_half_life:<12}{suggested}"
        )

    print()
    print("说明：存活时长 = valid_from 到被取代／失效的时刻，反映经验实际撑了多久。")
    print("样本数低于阈值时不给建议值；建议值需要人工确认后再改 mmem/memory/decay.py。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
