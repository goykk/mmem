"""A 档真实工单导入。

真实语料不适合直接扔进管线：字段名不统一、时间格式各异、"是否解决"写成各种说法，
还夹带个人信息。这一层负责三件事——映射、校验、脱敏扫描，然后才交给事件写入。

被拒的行不会静默丢弃：逐行给出原因，并写一份 sidecar 文件供人工处理。
计划书 W5 的验收口径是"字段完整率 ≥ 95%"，本模块直接把这个数算出来。
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import psycopg

from .corpus import load_corpus

# 缺任何一项都无法构造成一条可判分的经验。
# resolved 也是必填：留空会被当成"未闭环"，把未知结果记成失败证据，
# 整条经验的置信度会被凭空拉低——宁可不收这一行。
REQUIRED = (
    "ticket_id",
    "site",
    "asset_id",
    "occurred_at",
    "raw_text",
    "fault_code",
    "action",
    "resolved",
)

# 期望字段 → 是否必填
FIELD_SPEC = {
    "ticket_id": "工单号，用作幂等键",
    "site": "站点，作用域隔离用",
    "asset_id": "设备编号",
    "asset_model": "设备型号，条件匹配用",
    "batch": "设备批次，跨批次只提示不推荐",
    "fault_code": "故障码",
    "occurred_at": "发生时间，ISO 8601",
    "raw_text": "现象描述（不可信输入，导入后会被剥离指令性语句）",
    "action": "实际处置动作，多个用分号分隔",
    "resolved": "是否闭环（必填）：是/否、已解决/未解决、返修/1/0；判断不了的工单不要导出",
    "duration_min": "耗时（分钟），可空",
    "parts": "更换备件，多个用分号分隔，可空",
}

_TRUE = {"是", "已解决", "解决", "true", "1", "y", "yes"}
_FALSE = {"否", "未解决", "返修", "false", "0", "n", "no"}

# 只做能确定判定的模式；客户名称、人名这类无法可靠识别的，导入前需人工过一遍
_PII = {
    "手机号": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "邮箱": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "身份证": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
}


@dataclass
class RowIssue:
    line: int
    ticket_id: str
    reasons: list[str] = field(default_factory=list)
    pii: list[str] = field(default_factory=list)


@dataclass
class ImportReport:
    source: Path
    total: int = 0
    accepted: int = 0
    rejected: int = 0
    field_present: dict[str, int] = field(default_factory=dict)
    issues: list[RowIssue] = field(default_factory=list)
    rejects_path: Path | None = None
    blocked: str = ""  # 非空表示完整率未达门槛，一行都没有入库

    @property
    def completion_rate(self) -> float:
        if not self.total:
            return 0.0
        checks = self.total * len(REQUIRED)
        present = sum(self.field_present.get(name, 0) for name in REQUIRED)
        return present / checks if checks else 0.0

    @property
    def pii_rows(self) -> int:
        return sum(1 for issue in self.issues if issue.pii)


def _iter_rows(path: Path) -> Iterable[tuple[int, dict[str, Any]]]:
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as fh:
            for lineno, row in enumerate(csv.DictReader(fh), start=2):
                yield lineno, {k: (v or "").strip() for k, v in row.items() if k}
        return

    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            yield lineno, json.loads(line)


def _as_bool(value: Any) -> bool | None:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return None


def _split(value: Any) -> list[str]:
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[;；,，]", text) if part.strip()]


def _as_int(value: Any) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def validate_row(row: dict[str, Any]) -> list[str]:
    reasons = [f"缺少 {name}" for name in REQUIRED if not str(row.get(name, "")).strip()]
    occurred = str(row.get("occurred_at", "")).strip()
    if occurred and not reasons:
        try:
            datetime.fromisoformat(occurred)
        except ValueError:
            reasons.append("occurred_at 不是 ISO 8601 时间")
    resolved = row.get("resolved")
    if str(resolved or "").strip() and _as_bool(resolved) is None:
        reasons.append("resolved 无法解析为是否闭环")
    return reasons


def scan_pii(text: str) -> list[str]:
    return [name for name, pattern in _PII.items() if pattern.search(text)]


def _to_corpus_row(row: dict[str, Any], index: int) -> dict[str, Any]:
    actions = _split(row.get("action"))
    return {
        "id": str(row["ticket_id"]).strip(),
        "site": str(row["site"]).strip(),
        "asset_id": str(row["asset_id"]).strip(),
        "asset_model": str(row.get("asset_model", "")).strip(),
        "batch": str(row.get("batch", "")).strip(),
        "fault_code": str(row["fault_code"]).strip(),
        "occurred_at": str(row["occurred_at"]).strip(),
        "raw_text": str(row["raw_text"]).strip(),
        "actions": actions,
        "outcome": {
            "resolved": bool(_as_bool(row.get("resolved"))),
            "duration_min": _as_int(row.get("duration_min")),
            "parts": _split(row.get("parts")),
        },
    }


def import_rows(
    conn: psycopg.Connection,
    path: Path,
    *,
    tenant_id: str,
    dry_run: bool = False,
    min_completion: float = 0.95,
) -> ImportReport:
    from ..eval.embed import default_embedder

    report = ImportReport(source=path)
    accepted_rows: list[dict[str, Any]] = []

    for line, row in _iter_rows(path):
        report.total += 1
        for name in FIELD_SPEC:
            if str(row.get(name, "")).strip():
                report.field_present[name] = report.field_present.get(name, 0) + 1

        reasons = validate_row(row)
        pii = scan_pii(str(row.get("raw_text", "")))
        if reasons or pii:
            report.rejected += 1
            report.issues.append(
                RowIssue(line=line, ticket_id=str(row.get("ticket_id", "")), reasons=reasons, pii=pii)
            )
            continue

        accepted_rows.append(_to_corpus_row(row, len(accepted_rows)))

    report.accepted = len(accepted_rows)

    # 门槛必须在写库之前判：否则"完整率不足"只是打印一句话，数据其实已经进来了。
    if accepted_rows and report.completion_rate < min_completion:
        report.blocked = (
            f"必填字段完整率 {report.completion_rate:.1%} 低于门槛 {min_completion:.0%}，未入库"
        )

    if accepted_rows and not report.blocked:
        staging = path.with_suffix(".staged.jsonl")
        staging.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in accepted_rows) + "\n",
            encoding="utf-8",
        )
        if not dry_run:
            load_corpus(conn, staging, default_embedder(), tenant_id=tenant_id, actor="import_real")
        staging.unlink(missing_ok=True)

    if report.issues:
        rejects = path.with_suffix(".rejects.jsonl")
        rejects.write_text(
            "\n".join(
                json.dumps(
                    {"line": i.line, "ticket_id": i.ticket_id, "reasons": i.reasons, "pii": i.pii},
                    ensure_ascii=False,
                )
                for i in report.issues
            )
            + "\n",
            encoding="utf-8",
        )
        report.rejects_path = rejects

    return report
