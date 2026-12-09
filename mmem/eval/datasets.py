"""三套测试集的加载与校验。

格式错误直接抛错，不静默跳过——"字段不全就落人工队列"这条约定从数据入口开始执行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..ingest.corpus import iter_jsonl

ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = ROOT / "datasets"


class DatasetError(ValueError):
    """测试集格式错误。"""


def _require(raw: dict[str, Any], key: str, source: str) -> Any:
    if key not in raw:
        raise DatasetError(f"{source}: 缺少必填字段 {key!r}")
    return raw[key]


@dataclass(frozen=True)
class TransferTask:
    """经验迁移任务：给出新工单，判断该用哪个动作、能否闭环。"""

    task_id: str
    query: str
    site: str
    asset_id: str
    asset_model: str
    batch: str
    fault_code: str
    expected_action: str
    expected_closure: bool
    as_of: datetime | None = None


@dataclass(frozen=True)
class TemporalQuestion:
    """时序冲突题：同一组设备条件，问"当时"与问"现在"应有不同答案。"""

    qid: str
    site: str
    asset_model: str
    batch: str
    fault_code: str
    as_of: str
    expected: str


@dataclass(frozen=True)
class FalsificationCase:
    """证伪题：这条经验是否真的失效，系统在几次反向反馈内把它降权。

    truly_invalid 是人工标注的真实情况，系统的降权行为由公式算出——
    两者对照才能区分"该降的降了"与"不该降的被误杀"。
    """

    fid: str
    site: str
    asset_model: str
    batch: str
    fault_code: str
    action: str
    as_of: str
    truly_invalid: bool


def load_transfer(path: Path | None = None) -> list[TransferTask]:
    path = path or DATA_DIR / "demo" / "transfer.jsonl"
    tasks: list[TransferTask] = []
    for raw in iter_jsonl(path):
        expected = _require(raw, "expected", path.name)
        tasks.append(
            TransferTask(
                task_id=str(_require(raw, "task_id", path.name)),
                query=str(_require(raw, "query", path.name)),
                site=str(raw.get("site", "S1")),
                asset_id=str(raw.get("asset_id", "")),
                asset_model=str(raw.get("asset_model", "")),
                batch=str(raw.get("batch", "")),
                fault_code=str(raw.get("fault_code", "")),
                expected_action=str(_require(expected, "action_key", path.name)),
                expected_closure=bool(_require(expected, "closure", path.name)),
            )
        )
    if not tasks:
        raise DatasetError(f"{path.name}: 测试集为空")
    return tasks


def load_temporal(path: Path | None = None) -> list[TemporalQuestion]:
    path = path or DATA_DIR / "demo" / "temporal_conflict.jsonl"
    return [
        TemporalQuestion(
            qid=str(_require(raw, "qid", path.name)),
            site=str(raw.get("site", "S1")),
            asset_model=str(_require(raw, "asset_model", path.name)),
            batch=str(_require(raw, "batch", path.name)),
            fault_code=str(_require(raw, "fault_code", path.name)),
            as_of=str(_require(raw, "as_of", path.name)),
            expected=str(_require(raw, "expected", path.name)),
        )
        for raw in iter_jsonl(path)
    ]


def load_falsification(path: Path | None = None) -> list[FalsificationCase]:
    path = path or DATA_DIR / "demo" / "falsification.jsonl"
    return [
        FalsificationCase(
            fid=str(_require(raw, "fid", path.name)),
            site=str(raw.get("site", "S1")),
            asset_model=str(_require(raw, "asset_model", path.name)),
            batch=str(_require(raw, "batch", path.name)),
            fault_code=str(_require(raw, "fault_code", path.name)),
            action=str(_require(raw, "action", path.name)),
            as_of=str(_require(raw, "as_of", path.name)),
            truly_invalid=bool(_require(raw, "truly_invalid", path.name)),
        )
        for raw in iter_jsonl(path)
    ]
