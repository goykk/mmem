"""一键跑全量评估，产出可复现的报告。

流程：重建记忆 → 三个基线 + 本系统跑迁移集 → 时序集与证伪集验证机制
→ 五组消融 → 渲染报告。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmem.db import session  # noqa: E402
from mmem.eval.datasets import load_falsification, load_temporal, load_transfer  # noqa: E402
from mmem.eval.embed import default_embedder  # noqa: E402
from mmem.eval.readers import get_reader  # noqa: E402
from mmem.eval.report import build, render, threshold_rows  # noqa: E402
from mmem.eval.suites import run_falsification, run_temporal, run_transfer  # noqa: E402
from mmem.eval.systems import MemorySystem, build_baselines  # noqa: E402
from mmem.governance.authz import ENGINEER, Principal  # noqa: E402
from mmem.maintenance import reset_derived  # noqa: E402
from mmem.memory.change import apply_signals, detect  # noqa: E402
from mmem.pipeline.runner import PipelineRunner  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _as_of(conn, tenant: str):
    latest = conn.execute(
        "select max(occurred_at) from event where tenant_id = %s and tombstoned_at is null",
        (tenant,),
    ).fetchone()[0]
    return latest + timedelta(days=1)


def _rebuild(conn, tenant: str, *, apply_change: bool = True) -> None:
    reset_derived(conn, tenant)
    PipelineRunner(conn, tenant).run_all()
    if apply_change:
        apply_signals(conn, detect(conn, tenant))


def _unfreeze(conn, tenant: str) -> None:
    """A1：把冲突消解的结果全部放开，等价于"冲突条目全部保留"。"""
    conn.execute(
        """
        update experience
        set status = 'active', valid_to = null, superseded_by = null
        where tenant_id = %s and status in ('superseded', 'disputed', 'invalidated')
        """,
        (tenant,),
    )


def _ablation_row(name: str, change: str, report) -> dict:
    summary = report.summary
    return {
        "name": name,
        "change": change,
        "usable": summary["usable_rate"],
        "hit": summary["accuracy"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", default="demo")
    parser.add_argument("--reader", default="rule", choices=["rule", "openai"])
    parser.add_argument("--site", default="S1", help="跑消融时使用的站点")
    parser.add_argument("--out", type=Path, default=ROOT / "reports")
    parser.add_argument(
        "--tier", default="C", choices=["A", "B", "C"], help="语料档位；只有 A 档能支撑效果结论"
    )
    args = parser.parse_args()

    tasks = load_transfer()
    temporal_items = load_temporal()
    falsification_items = load_falsification()
    embedder = default_embedder()
    reader = get_reader(args.reader)

    transfer_reports: list[dict] = []
    ablation: list[dict] = []

    with session() as conn:
        _rebuild(conn, args.tenant)
        as_of = _as_of(conn, args.tenant)
        tasks = [replace(t, as_of=as_of) for t in tasks]

        for system in build_baselines(conn, args.tenant, reader):
            transfer_reports.append(run_transfer(conn, system, tasks).as_dict())

        principal = Principal(
            tenant_id=args.tenant, site_id=args.site, actor="eval", role=ENGINEER
        )
        full = MemorySystem(conn, principal, name="本系统 Full")
        full_report = run_transfer(conn, full, tasks).as_dict()
        transfer_reports.append(full_report)

        temporal_report = run_temporal(
            conn, tenant_id=args.tenant, questions=temporal_items
        ).as_dict()
        falsification_report = run_falsification(
            conn, tenant_id=args.tenant, cases=falsification_items
        ).as_dict()

        ablation.append(_ablation_row("Full", "完整系统", run_transfer(conn, full, tasks)))

        # A1：冲突不消解，全部保留
        _unfreeze(conn, args.tenant)
        a1 = MemorySystem(conn, principal, name="A1 去冲突消解")
        ablation.append(_ablation_row("A1", "冲突条目全部保留", run_transfer(conn, a1, tasks)))
        _rebuild(conn, args.tenant)

        # A2：不做条件匹配，只按语义检索
        a2 = MemorySystem(conn, principal, name="A2 去条件匹配", use_condition_filter=False)
        ablation.append(_ablation_row("A2", "去掉条件过滤，只做语义检索", run_transfer(conn, a2, tasks)))

        # A3：去掉时间衰减
        a3 = MemorySystem(conn, principal, name="A3 去时间衰减", use_decay=False)
        ablation.append(_ablation_row("A3", "置信度只加不减", run_transfer(conn, a3, tasks)))

        # A4：不应用变更触发失效
        _rebuild(conn, args.tenant, apply_change=False)
        a4 = MemorySystem(conn, principal, name="A4 去变更触发")
        ablation.append(_ablation_row("A4", "只留时间衰减", run_transfer(conn, a4, tasks)))
        _rebuild(conn, args.tenant)

        events = conn.execute(
            "select count(*) from event where tenant_id = %s and tombstoned_at is null", (args.tenant,)
        ).fetchone()[0]

    b1 = next(r for r in transfer_reports if r["name"].startswith("经验迁移集 · B1"))
    delta = (full_report["summary"]["accuracy"] - b1["summary"]["accuracy"]) * 100

    measured = {
        "G1 经验可用性": "未测（需人工判定 Top-3 是否可直接参考）",
        "G2 任务效果": f"{full_report['summary']['accuracy']:.1%}，相对 B1 {delta:+.1f}pp",
        "G3 证伪时效": f"{falsification_report['summary']['mean_demote_latency']:.1f} 次",
        "G4 误杀控制": f"{falsification_report['summary']['false_kill_rate']:.1%}",
        "G5 成本": f"{full_report['summary']['mean_context_chars']} 字（B1 {b1['summary']['mean_context_chars']} 字）",
        "G6 可追溯": f"{full_report['summary']['explainable_rate']:.0%}",
    }

    negative = [
        "A1/A2/A3/A4 的差值来自同一份合成语料，样本量不足，不能外推。",
        "时序集只有 6 题，置信区间很宽，准确率只能说明机制通了，说明不了水平。",
        "证伪集是公式级模拟，没有走真实回填链路；两类反馈序列（连续失败 / 成功—失败—成功）"
        "由人工指定，真实场景里的失败分布更复杂，误杀率可能被低估。",
        "回答器是规则替身，B0/B1 的绝对水平明显低于真实模型，基线与本系统的差距会被放大。",
    ]
    if next(r for r in ablation if r["name"] == "A3")["hit"] > next(
        r for r in ablation if r["name"] == "Full"
    )["hit"]:
        negative.append(
            "A3（去掉时间衰减）在本语料上反而优于 Full：语料最老的一段距评测时点超过一年，"
            "衰减把可用经验压到了需核对。这说明衰减的收益依赖语料新鲜度，当前数据无法验证它。"
        )
    if falsification_report["summary"]["false_kill_rate"] > 0.1:
        negative.append(
            f"证伪集误杀率 {falsification_report['summary']['false_kill_rate']:.0%}，"
            "超过 10% 的门槛：当前公式在证据量少时对单次失败过于敏感。"
        )

    report = build(
        reader=getattr(reader, "name", args.reader),
        embedder=type(embedder).__name__,
        embed_dim=embedder.dim,
        events=events,
        transfer=transfer_reports,
        temporal=temporal_report,
        falsification=falsification_report,
        ablation=ablation,
        thresholds=threshold_rows(measured),
        negative=negative,
        tier=args.tier,
    )

    args.out.mkdir(parents=True, exist_ok=True)
    json_path = args.out / "evaluation.json"
    md_path = args.out / "evaluation.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render(report), encoding="utf-8")

    print(render(report))
    print(f"JSON: {json_path}")
    print(f"Markdown: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
