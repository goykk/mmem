"""一条命令从零跑到评估报告。

依次完成：起数据库 → 建表 → 灌语料与词典 → 跑管线 → 变更检测 → 全量评估。
每一步都幂等，重复执行不会重复写入。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mmem.db import apply_schema, session, wait_for_db  # noqa: E402
from mmem.eval.embed import default_embedder  # noqa: E402
from mmem.ingest.corpus import load_corpus  # noqa: E402
from mmem.ingest.events import ensure_tenant  # noqa: E402
from mmem.maintenance import reset_derived  # noqa: E402
from mmem.memory.change import apply_signals, detect  # noqa: E402
from mmem.pipeline.align import entity_id_for, normalize  # noqa: E402
from mmem.pipeline.runner import PipelineRunner  # noqa: E402

TENANT = "demo"


def _step(index: int, total: int, text: str) -> None:
    print(f"[{index}/{total}] {text}")


def _start_database() -> None:
    try:
        subprocess.run(
            ["docker", "compose", "up", "-d"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        raise SystemExit("未找到 docker，请先安装 Docker Desktop 或手动启动 pgvector 容器")
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"docker compose 启动失败：{exc.stderr.strip()}")


def _seed_dictionary(conn, path: Path) -> int:
    from mmem.ingest.corpus import iter_jsonl

    inserted = 0
    for raw in iter_jsonl(path):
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
                entity_id_for(TENANT, entity_type, name),
                TENANT,
                entity_type,
                name,
                [normalize(entity_type, a) for a in raw.get("aliases", [])],
                raw.get("risk_level", "normal"),
            ),
        ).fetchone()
        if row:
            inserted += 1
    return inserted


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-docker", action="store_true", help="数据库已在运行")
    parser.add_argument("--skip-eval", action="store_true", help="只建库与写入，不跑评测")
    args = parser.parse_args()

    total = 7

    _step(1, total, "启动数据库")
    if not args.skip_docker:
        _start_database()
    wait_for_db(timeout_s=90)
    print("      pgvector 已就绪")

    _step(2, total, "应用 schema")
    apply_schema()
    print("      表已就绪")

    with session() as conn:
        _step(3, total, "导入语料")
        ensure_tenant(conn, TENANT)
        stats = load_corpus(conn, ROOT / "datasets" / "demo" / "corpus.jsonl", default_embedder())
        print(f"      事件 {stats['events']} 条，新增切片 {stats['chunks_inserted']} 条")

        _step(4, total, "灌实体词典")
        inserted = _seed_dictionary(conn, ROOT / "datasets" / "demo" / "dictionary.jsonl")
        print(f"      新增实体 {inserted} 条")

        _step(5, total, "重建记忆（抽取 → 对齐 → 冲突判定）")
        reset_derived(conn, TENANT)
        result = PipelineRunner(conn, TENANT).run_all()
        decisions = {k.replace("decision_", ""): v for k, v in result.items() if k.startswith("decision_")}
        print(f"      事件 {result['events']} 条，判定 {decisions}")

        _step(6, total, "变更检测与失效")
        signals = detect(conn, TENANT)
        affected = apply_signals(conn, signals)
        print(f"      疑似变更点 {len(signals)} 个，置失效经验 {affected} 条")

    if args.skip_eval:
        print("\n已跳过评测。")
        return 0

    _step(7, total, "全量评估")
    started = time.perf_counter()
    code = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_suite.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).returncode
    elapsed = time.perf_counter() - started
    if code != 0:
        print("      评估失败，请单独运行 scripts/run_suite.py 查看原因")
        return code
    print(f"      完成，用时 {elapsed:.1f}s，报告见 reports/evaluation.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
