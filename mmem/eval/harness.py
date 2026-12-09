"""评估 harness。

纪律先行：报告里必须同时出现 reader 标识、语料档位、样本量、置信区间。
只报一个准确率数字的评估，在企业场景里没有说服力。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from ..baselines.base import Baseline
from ..config import settings
from ..eval.datasets import TransferTask
from ..eval.metrics import accuracy, bootstrap_ci, mean, p95, pass_at_1, pass_pow_k
from ..eval.readers import Reader

DEMO_WARNING = (
    "本报告使用 datasets/demo 合成样例，且回答器为离线规则替身。"
    "所有数字仅用于验证链路是否跑通，不得作为效果结论，也不得写入简历或评估报告。"
)


@dataclass
class TaskResult:
    task_id: str
    baseline: str
    expected_action: str
    predicted_action: str | None
    expected_closure: bool
    predicted_closure: bool
    correct: bool
    latency_ms: float
    context_chars: int
    model_calls: int
    retrieved_sources: list[str] = field(default_factory=list)
    explainable: bool = False
    context_truncated: bool = False


@dataclass
class BaselineSummary:
    key: str
    label: str
    n_tasks: int
    accuracy: float
    ci_low: float
    ci_high: float
    pass_at_1: float
    pass_pow_5: float
    p95_latency_ms: float
    mean_context_chars: int
    model_calls_per_task: float
    explainable_rate: float
    truncated_tasks: int
    correct: int


class Harness:
    def __init__(self, conn: psycopg.Connection, reader: Reader, *, demo_data: bool = True) -> None:
        self._conn = conn
        self._reader = reader
        self._demo = demo_data

    # ------------------------------------------------------------------ 内部

    def _explainable(self, sources: list[str]) -> bool:
        """证据链完整 = 至少一条来源，且全部能回溯到未墓碑化的原始事件。"""
        if not sources:
            return False
        rows = self._conn.execute(
            "select count(*) from event where event_id = any(%s::uuid[]) and tombstoned_at is null",
            (sources,),
        ).fetchone()
        return bool(rows) and rows[0] == len(set(sources))

    def _run_task(self, baseline: Baseline, task: TransferTask) -> TaskResult:
        retrieval = baseline.retrieve(task)
        answer = self._reader.answer(task, retrieval.context_text)
        sources = retrieval.source_event_ids
        correct = answer.action_key == task.expected_action and answer.closure == task.expected_closure
        return TaskResult(
            task_id=task.task_id,
            baseline=baseline.key,
            expected_action=task.expected_action,
            predicted_action=answer.action_key,
            expected_closure=task.expected_closure,
            predicted_closure=answer.closure,
            correct=correct,
            latency_ms=round(retrieval.latency_ms, 3),
            context_chars=retrieval.context_chars,
            model_calls=answer.model_calls,
            retrieved_sources=sources,
            explainable=self._explainable(sources),
            context_truncated=retrieval.truncated,
        )

    # ------------------------------------------------------------------ 对外

    def run(self, baselines: list[Baseline], tasks: list[TransferTask], *, repeats: int = 1) -> dict:
        all_results: list[TaskResult] = []
        summaries: list[BaselineSummary] = []

        for baseline in baselines:
            runs_by_task: dict[str, list[bool]] = {task.task_id: [] for task in tasks}
            first_round: list[TaskResult] = []

            for round_no in range(repeats):
                for task in tasks:
                    result = self._run_task(baseline, task)
                    runs_by_task[task.task_id].append(result.correct)
                    if round_no == 0:
                        first_round.append(result)

            truncated = sum(1 for r in first_round if r.context_truncated)

            hits = [r.correct for r in first_round]
            runs = list(runs_by_task.values())
            ci_low, ci_high = bootstrap_ci(hits)
            summaries.append(
                BaselineSummary(
                    key=baseline.key,
                    label=baseline.label,
                    n_tasks=len(tasks),
                    accuracy=accuracy(hits),
                    ci_low=ci_low,
                    ci_high=ci_high,
                    pass_at_1=pass_at_1(runs),
                    pass_pow_5=pass_pow_k(runs, k=5),
                    p95_latency_ms=p95([r.latency_ms for r in first_round]),
                    mean_context_chars=int(mean([r.context_chars for r in first_round])),
                    model_calls_per_task=mean([r.model_calls for r in first_round]),
                    explainable_rate=accuracy([r.explainable for r in first_round]),
                    truncated_tasks=truncated,
                    correct=sum(1 for h in hits if h),
                )
            )
            all_results.extend(first_round)

        return {
            "meta": {
                "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                "reader": getattr(self._reader, "name", type(self._reader).__name__),
                "embed_dim": settings.embed_dim,
                "demo_data": self._demo,
                "repeats": repeats,
                "n_tasks": len(tasks),
                "warning": DEMO_WARNING if self._demo else None,
            },
            "summaries": [asdict(s) for s in summaries],
            "results": [asdict(r) for r in all_results],
        }


def render_markdown(report: dict) -> str:
    meta = report["meta"]
    lines = [
        "# 评测报告（基线）",
        "",
        f"- 生成时间：{meta['generated_at']}",
        f"- 回答器：`{meta['reader']}`",
        f"- 样本量：{meta['n_tasks']} 题 × {meta['repeats']} 次",
        "",
    ]
    if meta.get("warning"):
        lines += [f"> ⚠️ {meta['warning']}", ""]

    lines += [
        "| 基线 | 一次解决率 | 95% 置信区间 | pass@1 | pass^5 | p95 检索延迟 | 平均上下文 | 可解释率 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in report["summaries"]:
        pass_k = "—" if s["pass_pow_5"] != s["pass_pow_5"] else f"{s['pass_pow_5']:.1%}"
        lines.append(
            f"| {s['key']} {s['label']} | {s['accuracy']:.1%} ({s['correct']}/{s['n_tasks']}) "
            f"| [{s['ci_low']:.1%}, {s['ci_high']:.1%}] "
            f"| {s['pass_at_1']:.1%} | {pass_k} "
            f"| {s['p95_latency_ms']:.2f} ms | {s['mean_context_chars']} 字 "
            f"| {s['explainable_rate']:.0%} |"
        )

    truncated = {s["key"]: s["truncated_tasks"] for s in report["summaries"] if s["truncated_tasks"]}
    if truncated:
        detail = "、".join(f"{k} 有 {v} 题" for k, v in truncated.items())
        lines += ["", f"> 上下文被截断：{detail}。截断会让这些题的结果不可比，需同时报告。"]

    lines += ["", "## 逐题明细", "", "| 任务 | 基线 | 期望动作 | 预测动作 | 结果 |", "| --- | --- | --- | --- | --- |"]
    for r in report["results"]:
        mark = "✓" if r["correct"] else "✗"
        lines.append(
            f"| {r['task_id']} | {r['baseline']} | {r['expected_action']} "
            f"| {r['predicted_action'] or '—'} | {mark} |"
        )
    return "\n".join(lines) + "\n"


def write_report(report: dict, out_dir: Path, stem: str = "baseline") -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path
