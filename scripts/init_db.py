"""建库：等待数据库就绪并应用 schema。可重复执行。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import apply_schema, wait_for_db  # noqa: E402


def main() -> int:
    wait_for_db()
    apply_schema()
    print("schema 已应用")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
