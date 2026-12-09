"""A3 / A4 消融：只改一个变量，看它到底值多少。

消融必须在"被操纵的变量真的起作用"的数据上做，否则两组数字一样并不说明设计多余，
只说明这份数据没碰到那个场景。所以分两个套件：

A4（去变更触发）跑 corpus_shift：同一动作连续成功 → 连续失败，模拟备件换代。
A3（去时间衰减）跑 demo：语料跨度两年，旧证据的置信度明显更低。
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.eval.datasets import load_transfer  # noqa: E402
from mmem.eval.embed import default_embedder  # noqa: E402
from mmem.eval.metrics import accuracy  # noqa: E402
from mmem.governance.authz import ENGINEER, Principal  # noqa: E402
from mmem.ingest.corpus import load_corpus  # noqa: E402
from mmem.maintenance import reset_derived  # noqa: E402
from mmem.memory.change import apply_signals, detect  # noqa: E402
from mmem.pipeline.runner import PipelineRunner  # noqa: E402
from mmem.retrieval.service import direct_hit, has_any_direct, search  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _ensure_corpus(conn, tenant: str, corpus: Path) -> None:
    count = conn.execute("select count(*) from event where tenant_id = %s", (tenant,)).fetchone()[0]
    if count == 0:
        load_corpus(conn, corpus, default_embedder(), tenant_id=tenant)


def _evaluate(conn, tenant: str, tasks, as_of, *, use_decay: bool) -> tuple[float, float, float]:
    stale_actions = {s.action_name for s in detect(conn, tenant)}
    usable: list[bool] = []
    hits: list[bool] = []
    stale: list[bool] = []

    for task in tasks:
        principal = Principal(
            tenant_id=tenant, site_id=task.site, actor="ablation", role=ENGINEER
        )
        result = search(
            conn,
            principal=principal,
            context={
                "asset_model": task.asset_model,
                "batch": task.batch,
                "fault_code": task.fault_code,
            },
            query_text=task.query,
            as_of=as_of,
            use_decay=use_decay,
        )
        shown = [
            action
            for items in result.groups.values()
            for candidate in items
            for action in candidate.action_sequence
        ]
        usable.append(has_any_direct(result))
        hits.append(direct_hit(result, task.expected_action))
        stale.append(any(action in stale_actions for action in shown))

    return accuracy(usable), accuracy(hits), accuracy(stale)


def _run_suite(
    *,
    title: str,
    tenant: str,
    corpus: Path,
    tasks_path: Path,
    configs,
) -> None:
    tasks = load_transfer(tasks_path)
    print(f"\n{title}")
    print(f"  语料 {corpus.name}　任务 {len(tasks)}")
    print(f"  {'配置':16}{'Top-3 可用率':14}{'动作命中率':12}{'旧做法残留率'}")

    for name, apply_change, use_decay in configs:
        with session() as conn:
            _ensure_corpus(conn, tenant, corpus)
            reset_derived(conn, tenant)
            PipelineRunner(conn, tenant).run_all()

            signals = detect(conn, tenant)
            if apply_change:
                apply_signals(conn, signals)

            latest = conn.execute(
                "select max(occurred_at) from event where tenant_id = %s", (tenant,)
            ).fetchone()[0]
            as_of = latest + timedelta(days=1)
            usable_rate, hit_rate, stale_rate = _evaluate(
                conn, tenant, tasks, as_of, use_decay=use_decay
            )
        print(f"  {name:16}{usable_rate:<14.1%}{hit_rate:<12.1%}{stale_rate:.1%}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-a3", action="store_true")
    parser.add_argument("--skip-a4", action="store_true")
    args = parser.parse_args()

    if not args.skip_a3:
        _run_suite(
            title="A3 消融：时间衰减是否必要（语料跨度约两年）",
            tenant="demo",
            corpus=ROOT / "datasets" / "demo" / "corpus.jsonl",
            tasks_path=ROOT / "datasets" / "demo" / "transfer.jsonl",
            configs=(
                ("Full", True, True),
                ("A3 去时间衰减", True, False),
            ),
        )

    if not args.skip_a4:
        _run_suite(
            title="A4 消融：变更触发是否必要（含一次备件换代）",
            tenant="demo_shift",
            corpus=ROOT / "datasets" / "demo" / "corpus_shift.jsonl",
            tasks_path=ROOT / "datasets" / "demo" / "transfer_shift.jsonl",
            configs=(
                ("Full", True, True),
                ("A4 去变更触发", False, True),
            ),
        )

    print("\n说明：合成语料 + 离线向量化，数字用于判断机制是否起作用，不作为效果结论。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
