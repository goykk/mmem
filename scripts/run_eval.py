"""跑基线评测，产出可复现的报告。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.baselines import FullContextBaseline, RagBaseline  # noqa: E402
from mmem.db import session  # noqa: E402
from mmem.eval.datasets import load_transfer  # noqa: E402
from mmem.eval.embed import default_embedder  # noqa: E402
from mmem.eval.harness import Harness, render_markdown, write_report  # noqa: E402
from mmem.eval.readers import get_reader  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reader", default="rule", choices=["rule", "openai"])
    parser.add_argument("--repeats", type=int, default=1, help="pass^k 需要重复运行")
    parser.add_argument("--baselines", default="B0,B1")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--out", type=Path, default=ROOT / "reports")
    parser.add_argument("--stem", default="baseline")
    args = parser.parse_args()

    tasks = load_transfer()
    embedder = default_embedder()
    reader = get_reader(args.reader)

    with session() as conn:
        registry = {
            "B0": lambda: FullContextBaseline(conn, tenant_id=args.tenant),
            "B1": lambda: RagBaseline(conn, embedder, tenant_id=args.tenant, top_k=args.top_k),
        }
        selected = [registry[key.strip()]() for key in args.baselines.split(",") if key.strip()]
        harness = Harness(conn, reader, demo_data=True)
        report = harness.run(selected, tasks, repeats=args.repeats)

    json_path, md_path = write_report(report, args.out, stem=args.stem)
    print(render_markdown(report))
    print(f"JSON: {json_path}")
    print(f"Markdown: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
