"""导入工单语料：JSONL → 不可变事件 + 检索切片。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.eval.embed import default_embedder  # noqa: E402
from mmem.ingest.corpus import load_corpus  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=ROOT / "datasets" / "demo" / "corpus.jsonl")
    parser.add_argument("--tenant", default="demo")
    args = parser.parse_args()

    embedder = default_embedder()
    with session() as conn:
        stats = load_corpus(conn, args.corpus, embedder, tenant_id=args.tenant)

    print(f"语料：{args.corpus.relative_to(ROOT)}")
    print(f"向量化：{type(embedder).__name__}（dim={embedder.dim}）")
    print(f"事件：{stats['events']} 条；新增切片：{stats['chunks_inserted']} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
