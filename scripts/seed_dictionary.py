"""初始化实体词典。

生产环境中这份词典由知识管理员维护；这里用种子文件模拟"已经建好的词典"。
故意不收录 realign-spindle，用来验证词典未命中时的候选实体与人工队列路径。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.ingest.corpus import iter_jsonl  # noqa: E402
from mmem.ingest.events import ensure_tenant  # noqa: E402
from mmem.pipeline.align import entity_id_for, normalize  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dictionary", type=Path, default=ROOT / "datasets" / "demo" / "dictionary.jsonl"
    )
    parser.add_argument("--tenant", default="demo")
    args = parser.parse_args()

    inserted = 0
    with session() as conn:
        ensure_tenant(conn, args.tenant)
        for raw in iter_jsonl(args.dictionary):
            entity_type = raw["entity_type"]
            name = normalize(entity_type, raw["canonical_name"])
            row = conn.execute(
                """
                insert into entity (entity_id, tenant_id, entity_type, canonical_name,
                                    aliases, status, risk_level)
                values (%s, %s, %s, %s, %s, 'confirmed', %s)
                on conflict (tenant_id, entity_type, canonical_name) do nothing
                returning entity_id
                """,
                (
                    entity_id_for(args.tenant, entity_type, name),
                    args.tenant,
                    entity_type,
                    name,
                    [normalize(entity_type, a) for a in raw.get("aliases", [])],
                    raw.get("risk_level", "normal"),
                ),
            ).fetchone()
            if row:
                inserted += 1
            else:
                # 词典已存在时补别名与风险等级，方便反复执行本脚本
                conn.execute(
                    """
                    update entity set aliases = %s, risk_level = %s
                    where tenant_id = %s and entity_type = %s and canonical_name = %s
                    """,
                    (
                        [normalize(entity_type, a) for a in raw.get("aliases", [])],
                        raw.get("risk_level", "normal"),
                        args.tenant,
                        entity_type,
                        name,
                    ),
                )

    print(f"词典：{args.dictionary.relative_to(ROOT)}")
    print(f"新增实体：{inserted} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
