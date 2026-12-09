"""抽取步骤。

三类失败各有去处，都不静默丢弃：
- 抽不出来（缺故障码、原文为空）→ needs_human
- 抽出来但不符合 Schema → needs_human，错误详情落库
- 条件不可求值 → needs_human，因为下游没法定"这条经验能不能用"
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import jsonschema

from ..governance.injection import sanitize
from .conditions import ConditionError, validate as validate_condition

SCHEMA_PATH = Path(__file__).resolve().parent.parent.parent / "schemas" / "extraction.schema.json"
SCHEMA_VERSION = "extraction/1"
_SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class EventRecord:
    event_id: str
    tenant_id: str
    asset_id: str
    occurred_at: datetime
    raw_text: str
    structured: dict[str, Any]
    outcome: dict[str, Any]


@dataclass(frozen=True)
class ExtractionResult:
    payload: dict[str, Any] | None
    errors: tuple[str, ...] = ()
    stripped: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.payload is not None and not self.errors

    def as_error_json(self) -> dict[str, Any]:
        return {"errors": list(self.errors), "schema_version": SCHEMA_VERSION}


class Extractor(Protocol):
    name: str

    def extract(self, record: EventRecord) -> ExtractionResult: ...


def _normalize_fault_code(value: Any) -> str:
    return str(value or "").replace(" ", "").upper()


class RuleExtractor:
    """确定性抽取。结构化字段优先，原文只用来补现象描述。

    这条路径扛住大部分工单；剩下来的边界样本才该交给模型，而不是每条都过一次大模型。
    """

    name = "rule"

    def extract(self, record: EventRecord) -> ExtractionResult:
        structured = record.structured or {}
        outcome = record.outcome or {}

        fault_code = _normalize_fault_code(structured.get("fault_code"))
        # 工单文本是不可信输入：先剥离指令性语句，再当现象用
        symptom, stripped = sanitize(record.raw_text or "")
        symptom = symptom.strip()
        actions = [str(a).strip() for a in structured.get("actions") or [] if str(a).strip()]
        parts = [str(p).strip() for p in outcome.get("parts") or [] if str(p).strip()]

        errors: list[str] = []
        if not fault_code:
            errors.append("缺少故障码：工单未提供 structured.fault_code")
        if len(symptom) < 2:
            errors.append("现象描述为空：raw_text 不足以支撑症状匹配")
        if not actions:
            errors.append("缺少处置动作：无法构造动作序列")

        if errors:
            return ExtractionResult(payload=None, errors=tuple(errors), stripped=tuple(stripped))

        trigger_predicates = [
            {"field": "fault_code", "op": "eq", "value": fault_code},
        ]
        if structured.get("asset_model"):
            trigger_predicates.insert(
                0, {"field": "asset_model", "op": "eq", "value": str(structured["asset_model"])}
            )
        if structured.get("batch"):
            trigger_predicates.insert(
                1, {"field": "batch", "op": "eq", "value": str(structured["batch"])}
            )

        payload: dict[str, Any] = {
            "event_elements": {
                "asset_id": record.asset_id,
                "asset_model": str(structured.get("asset_model", "")),
                "batch": str(structured.get("batch", "")),
                "fault_code": fault_code,
                "symptom": symptom,
            },
            "result_signal": {
                "closed": bool(outcome.get("resolved")),
                "duration_min": outcome.get("duration_min"),
                "parts": parts,
                "anomaly": outcome.get("anomaly"),
            },
            "candidate_facts": [
                {"subject": record.asset_id, "predicate": "fault_code", "object": fault_code}
            ],
            "candidate_experiences": [
                {
                    "trigger": {"all": trigger_predicates},
                    "action_sequence": actions,
                    "expected_effect": "故障消除" if outcome.get("resolved") else None,
                    "outcome": "resolved" if outcome.get("resolved") else "unresolved",
                }
            ],
        }
        if structured.get("asset_model"):
            payload["candidate_facts"].append(
                {
                    "subject": record.asset_id,
                    "predicate": "asset_model",
                    "object": str(structured["asset_model"]),
                }
            )

        return ExtractionResult(payload=payload, errors=tuple(self._validate(payload)), stripped=tuple(stripped))

    @staticmethod
    def _validate(payload: dict[str, Any]) -> list[str]:
        errors = [
            f"{'/'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}"
            for err in jsonschema.Draft202012Validator(_SCHEMA).iter_errors(payload)
        ]
        for index, exp in enumerate(payload.get("candidate_experiences") or []):
            try:
                validate_condition(exp["trigger"], f"candidate_experiences[{index}].trigger")
            except ConditionError as exc:
                errors.append(str(exc))
        return errors


def load_events(conn, tenant_id: str, limit: int | None = None) -> list[EventRecord]:
    """按发生时间顺序取事件。顺序很关键：早的工单要成为晚的工单的历史对照。"""
    sql = """
        select event_id::text, tenant_id, asset_id, occurred_at, raw_text, structured, outcome
        from event
        where tenant_id = %s and tombstoned_at is null
        order by occurred_at, event_id
    """
    params: list[Any] = [tenant_id]
    if limit:
        sql += " limit %s"
        params.append(limit)

    return [
        EventRecord(
            event_id=row[0],
            tenant_id=row[1],
            asset_id=row[2],
            occurred_at=row[3],
            raw_text=row[4],
            structured=row[5] or {},
            outcome=row[6] or {},
        )
        for row in conn.execute(sql, params).fetchall()
    ]
