"""评估报告。

骨架里必须固定几件事，否则数字再漂亮也站不住：
1. 元信息（语料、样本量、回答器、向量化）写在最前；
2. 冻结门槛逐条对照，达标与否都写；
3. 未运行的部分显式列为未运行，不填估算值；
4. 负面结果单独一节，不能藏在附录里。
"""

from __future__ import annotations

from datetime import datetime, timezone

from .metrics import FROZEN_THRESHOLDS

WARNINGS = {
    "A": "语料为脱敏真实工单。仍需确认回答模型版本已写入报告，否则数字仍不可比。",
    "B": "语料为公开数据，只能验证方法可迁移性，不得用于效果结论。",
    "C": (
        "本报告使用 datasets/demo 合成样例，回答器为离线规则替身，向量化为字面哈希。"
        "所有数字仅用于验证评估链路是否跑通，不得作为效果结论，也不得写入简历或评估报告。"
    ),
}

NOT_RUN = [
    ("B2 Mem0 开源版", "需要独立运行时与模型调用，本期未接入"),
    ("B3 Graphiti 直接使用", "需要图数据库与上游版本绑定，本期未接入"),
    ("A5 规则仲裁全换模型仲裁", "本系统尚无模型仲裁通道，规则已覆盖全部样本"),
    ("pass^5 稳定性", "回答器确定性，重复运行结果恒等，须接入真实模型后才有意义"),
]


def _fmt(value: float | None, digits: int = 1, suffix: str = "%") -> str:
    if value is None or value != value:
        return "—"
    return f"{value:.{digits}f}{suffix}"


TIER_NOTE = {
    "A": "语料为脱敏真实工单，表中的效果数字可以进入结论。",
    "B": "语料为公开数据，只能验证方法可迁移性，不构成效果结论。",
    "C": "语料为合成样例，只能验证链路是否跑通，不构成效果结论。",
}


def render(report: dict) -> str:
    meta = report["meta"]
    lines: list[str] = ["# 评估报告", ""]

    lines += [
        f"- 生成时间：{meta['generated_at']}",
        f"- 语料档位：{meta['tier']} 档，共 {meta['events']} 条工单",
        f"- 回答器：`{meta['reader']}`　向量化：`{meta['embedder']}`（dim={meta['embed_dim']}）",
        f"- 迁移集：{meta['transfer_tasks']} 题　时序集：{meta['temporal_items']} 题　"
        f"证伪集：{meta['falsification_items']} 条",
        "",
        f"> ⚠️ {meta.get('warning', '')}",
        "",
        f"> 档位说明：{TIER_NOTE.get(meta['tier'], '')}",
        "",
    ]

    lines += ["## 一、主结果：一次解决率（迁移集）", ""]
    lines += [
        "| 系统 | 一次解决率 | 95% 置信区间 | p95 检索延迟 | 平均上下文 | 可解释率 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in report["transfer"]:
        s = row["summary"]
        lines.append(
            f"| {row['name']} | {_fmt(s['accuracy'] * 100)} ({int(s['accuracy'] * s['tasks'])}/{s['tasks']}) "
            f"| [{_fmt(s['ci_low'] * 100)}, {_fmt(s['ci_high'] * 100)}] "
            f"| {s['p95_latency_ms']:.1f} ms | {s['mean_context_chars']} 字 "
            f"| {_fmt(s['explainable_rate'] * 100, 0)} |"
        )

    lines += ["", "### 逐题明细", "", "| 系统 | 任务 | 期望 | 预测 | 档位 | 结果 |", "| --- | --- | --- | --- | --- | --- |"]
    for row in report["transfer"]:
        for item in row["rows"]:
            mark = "✓" if item["correct"] else "✗"
            lines.append(
                f"| {row['name']} | {item['task_id']} | {item['expected']} "
                f"| {item['predicted'] or '—'} | {item['tier'] or '—'} | {mark} |"
            )

    lines += ["", "## 二、机制验证", ""]
    temporal = report["temporal"]
    t = temporal["summary"]
    lines += [
        f"**时序冲突集**（{t['questions']} 题）：当时/现在双问答准确率 "
        f"{_fmt(t['accuracy'] * 100)}，95% 置信区间 "
        f"[{_fmt(t['ci_low'] * 100)}, {_fmt(t['ci_high'] * 100)}]。",
        "",
        "| 题号 | 问的时间点 | 期望 | 预测 | 结果 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in temporal["rows"]:
        lines.append(
            f"| {item['qid']} | {item['as_of']} | {item['expected']} "
            f"| {item['predicted'] or '—'} | {'✓' if item['correct'] else '✗'} |"
        )

    falsification = report["falsification"]
    f = falsification["summary"]
    lines += [
        "",
        f"**证伪集**（{f['cases']} 条，可评估 {f['evaluated']} 条）：平均降权延迟 "
        f"{_fmt(f['mean_demote_latency'], 1, ' 次')}，最大 "
        f"{f['max_demote_latency'] if f['max_demote_latency'] else '—'} 次，误杀率 "
        f"{_fmt(f['false_kill_rate'] * 100)}。",
        "",
        "> 模拟规则：真实失效的案例喂连续失败，仍有效的案例喂「成功—失败—成功」。"
        "降权判定用先验基线 0.5（失败证据压过成功证据），不用分档线 0.65。",
        "> 两类序列的差异正是这个测试集要测的东西：如果两类都喂连续失败，"
        "结果只会是「失败累加必然降权」，说明不了任何问题。",
        "",
        "| 编号 | 动作 | 真实失效 | 第几次降权 | 误杀 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in falsification["rows"]:
        lines.append(
            f"| {item['fid']} | {item.get('action', '—')} "
            f"| {'是' if item.get('truly_invalid') else '否'} "
            f"| {item['demote_at'] if item['demote_at'] else '未降权'} "
            f"| {'是' if item.get('mis_kill') else '否'} |"
        )

    lines += ["", "## 三、消融", ""]
    lines += ["| 组别 | 变更 | Top-3 可用率 | 动作命中率 |", "| --- | --- | --- | --- |"]
    for row in report["ablation"]:
        lines.append(
            f"| {row['name']} | {row['change']} | {_fmt(row['usable'] * 100)} "
            f"| {_fmt(row['hit'] * 100)} |"
        )
    lines += [
        "",
        "> 旧做法残留率需要专门构造含工程变更的语料，见 `python scripts/run_ablation.py`。",
    ]

    lines += ["", "## 四、冻结门槛对照", ""]
    lines += ["| 门槛 | 目标 | 本期实测 | 判定 |", "| --- | --- | --- | --- |"]
    for row in report["thresholds"]:
        lines.append(f"| {row['name']} | {row['target']} | {row['measured']} | {row['verdict']} |")
    lines += [
        "",
        "> 门槛值是计划书设定的目标，不是实测结果。判为「待测」的项目需要 A 档真实语料与真实模型接口。",
    ]

    lines += ["", "## 五、未运行项", ""]
    for name, reason in NOT_RUN:
        lines.append(f"- **{name}**：{reason}")

    lines += ["", "## 六、必须披露的负面结果", ""]
    for item in report["negative"]:
        lines.append(f"- {item}")

    return "\n".join(lines) + "\n"


def build(
    *,
    reader: str,
    embedder: str,
    embed_dim: int,
    events: int,
    transfer,
    temporal,
    falsification,
    ablation,
    thresholds,
    negative,
    tier: str = "C",
) -> dict:
    return {
        "meta": {
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "tier": tier,
            "warning": WARNINGS.get(tier, WARNINGS["C"]),
            "reader": reader,
            "embedder": embedder,
            "embed_dim": embed_dim,
            "events": events,
            "transfer_tasks": transfer[0]["summary"]["tasks"] if transfer else 0,
            "temporal_items": temporal["summary"]["questions"],
            "falsification_items": falsification["summary"]["cases"],
        },
        "transfer": transfer,
        "temporal": temporal,
        "falsification": falsification,
        "ablation": ablation,
        "thresholds": thresholds,
        "negative": negative,
    }


def threshold_rows(measured: dict[str, str]) -> list[dict]:
    rows = []
    for threshold in FROZEN_THRESHOLDS:
        value = measured.get(threshold.name)
        tested = value is not None and not value.startswith("未测")
        rows.append(
            {
                "name": threshold.name,
                "target": threshold.target,
                "measured": value or "未测",
                "verdict": "已测" if tested else "待测",
            }
        )
    return rows
