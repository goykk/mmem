"""三套测试集的 runner。

每套只回答一个问题：迁移集问"有没有用"，时序集问"当时与现在分不分得清"，
证伪集问"该降的降了没有、不该降的有没有误杀"。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

import psycopg

from ..governance.authz import ENGINEER, Principal
from ..memory.change import trigger_fields
from ..memory.confidence import PRIOR_BASELINE, from_weighted_outcomes
from ..memory.decay import DEFAULT_CLASS, weight as decay_weight
from ..memory.temporal import resolve_at
from .datasets import FalsificationCase, TemporalQuestion, TransferTask
from .metrics import accuracy, bootstrap_ci, mean, p95
from .systems import Prediction

MAX_FEEDBACK = 5


@dataclass
class SuiteReport:
    name: str
    rows: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"name": self.name, "summary": self.summary, "rows": self.rows}


def _explainable(conn: psycopg.Connection, sources: tuple[str, ...]) -> bool:
    if not sources:
        return False
    count = conn.execute(
        "select count(*) from event where event_id = any(%s::uuid[]) and tombstoned_at is null",
        (list(sources),),
    ).fetchone()[0]
    return count == len(set(sources))


def run_transfer(
    conn: psycopg.Connection,
    system,
    tasks: list[TransferTask],
    *,
    repeats: int = 1,
) -> SuiteReport:
    predictions: list[Prediction] = []
    hits: list[list[bool]] = [[] for _ in tasks]

    for _ in range(repeats):
        for index, task in enumerate(tasks):
            prediction = system.answer(task)
            hits[index].append(
                prediction.action_key == task.expected_action
                and prediction.closure == task.expected_closure
            )
            if len(predictions) < len(tasks):
                predictions.append(prediction)

    first_round = [values[0] for values in hits]
    ci_low, ci_high = bootstrap_ci(first_round)
    summary = {
        "tasks": len(tasks),
        "accuracy": accuracy(first_round),
        "ci_low": ci_low,
        "ci_high": ci_high,
        "usable_rate": accuracy([p.tier == "可直接参考" for p in predictions]),
        "closure_rate": accuracy([p.closure for p in predictions]),
        "pass_at_1": accuracy(first_round),
        "pass_pow_k": accuracy([all(v) for v in hits]) if repeats >= 2 else float("nan"),
        "p95_latency_ms": p95([p.latency_ms for p in predictions]),
        "mean_context_chars": int(mean([p.context_chars for p in predictions])),
        "model_calls_per_task": mean([p.model_calls for p in predictions]),
        "explainable_rate": accuracy([_explainable(conn, p.sources) for p in predictions]),
    }
    rows = [
        {
            "task_id": task.task_id,
            "expected": task.expected_action,
            "predicted": predictions[index].action_key,
            "tier": predictions[index].tier,
            "correct": first_round[index],
        }
        for index, task in enumerate(tasks)
    ]
    return SuiteReport(name=f"经验迁移集 · {system.name}", rows=rows, summary=summary)


def run_temporal(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    questions: list[TemporalQuestion],
) -> SuiteReport:
    hits: list[bool] = []
    rows: list[dict] = []
    for question in questions:
        as_of = datetime.fromisoformat(question.as_of)
        principal = Principal(
            tenant_id=tenant_id, site_id=question.site, actor="eval", role=ENGINEER
        )
        found = resolve_at(
            conn,
            principal=principal,
            context={
                "asset_model": question.asset_model,
                "batch": question.batch,
                "fault_code": question.fault_code,
            },
            as_of=as_of,
        )
        predicted = found[0].action_sequence[0] if found and found[0].action_sequence else None
        hit = predicted == question.expected
        hits.append(hit)
        rows.append(
            {
                "qid": question.qid,
                "as_of": question.as_of,
                "expected": question.expected,
                "predicted": predicted,
                "correct": hit,
            }
        )
    low, high = bootstrap_ci(hits)
    return SuiteReport(
        name="时序冲突集 · 当时/现在双问答",
        rows=rows,
        summary={"questions": len(questions), "accuracy": accuracy(hits), "ci_low": low, "ci_high": high},
    )


def _outcomes(conn: psycopg.Connection, experience_id: str) -> list[tuple[str, datetime]]:
    return conn.execute(
        "select result, occurred_at from experience_outcome where experience_id = %s",
        (experience_id,),
    ).fetchall()


def _find_experience(
    conn: psycopg.Connection, tenant_id: str, case: FalsificationCase, as_of: datetime
) -> str | None:
    rows = conn.execute(
        """
        select experience_id::text, trigger
        from experience
        where tenant_id = %s and site_id = %s
          and action_sequence->>0 = %s
          and status <> 'retracted'
          and valid_from <= %s and (valid_to is null or valid_to > %s)
        order by confidence desc
        """,
        (tenant_id, case.site, case.action, as_of, as_of),
    ).fetchall()
    for experience_id, trigger in rows:
        fields = trigger_fields(trigger)
        if fields.get("asset_model") == case.asset_model and fields.get("fault_code") == case.fault_code:
            return experience_id
    return None


def run_falsification(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    cases: list[FalsificationCase],
) -> SuiteReport:
    """模拟反向反馈，看系统能否区分"规律性失效"与"偶发失手"。

    两类案例的反馈序列不同，这是这个测试集的全部意义所在：
    - 真实失效：旧做法确实坏了，会连续失败；
    - 仍有效（假警报）：整体仍 work，只是中间出过一次岔子，序列为成功—失败—成功。

    如果两类都用连续失败去喂，那测的只是"失败累加必然压低置信度"这个恒等式，
    什么也说明不了。

    降权判定用先验基线 0.5，不用分档线 0.65：掉到"需核对"只要求人复核，
    不代表这条经验被判失效。
    """
    rows: list[dict] = []
    demote_latencies: list[int] = []
    false_kills = 0
    evaluated = 0

    for case in cases:
        as_of = datetime.fromisoformat(case.as_of)
        experience_id = _find_experience(conn, tenant_id, case, as_of)
        if experience_id is None:
            rows.append({"fid": case.fid, "demote_at": None, "note": "经验不存在"})
            continue

        evaluated += 1
        base = _outcomes(conn, experience_id)
        base_items = [
            (
                result == "resolved",
                decay_weight((as_of - occurred_at).total_seconds() / 86400.0, DEFAULT_CLASS),
            )
            for result, occurred_at in base
        ]

        # 真实失效喂连续失败；仍有效的喂"成功—失败—成功"，模拟一次失手
        sequence = [False] * MAX_FEEDBACK if case.truly_invalid else [True, False, True]

        demote_at = None
        for step in range(1, len(sequence) + 1):
            items = base_items + [(sequence[i], 1.0) for i in range(step)]
            if from_weighted_outcomes(items) < PRIOR_BASELINE:
                demote_at = step
                break

        if demote_at is not None:
            demote_latencies.append(demote_at)
            if not case.truly_invalid:
                false_kills += 1

        rows.append(
            {
                "fid": case.fid,
                "action": case.action,
                "truly_invalid": case.truly_invalid,
                "demote_at": demote_at,
                "mis_kill": demote_at is not None and not case.truly_invalid,
            }
        )

    return SuiteReport(
        name="证伪集 · 降权延迟与误杀",
        rows=rows,
        summary={
            "cases": len(cases),
            "evaluated": evaluated,
            "mean_demote_latency": mean([float(v) for v in demote_latencies]),
            "max_demote_latency": max(demote_latencies) if demote_latencies else None,
            "false_kill_rate": false_kills / evaluated if evaluated else float("nan"),
        },
    )
