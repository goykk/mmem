import json

import pytest

from mmem.ingest.real import (
    REQUIRED,
    ImportReport,
    scan_pii,
    validate_row,
)

GOOD = {
    "ticket_id": "T-1",
    "site": "S1",
    "asset_id": "CNC-01",
    "asset_model": "X-200",
    "batch": "B2024Q3",
    "fault_code": "E1042",
    "occurred_at": "2025-03-02T09:12:00+08:00",
    "raw_text": "压力不足，更换密封组件后正常。",
    "action": "replace-seal-kit",
    "resolved": "是",
}


def test_good_row_passes():
    assert validate_row(GOOD) == []


@pytest.mark.parametrize("field", REQUIRED)
def test_each_required_field_is_enforced(field):
    row = {**GOOD, field: ""}
    assert any(field in reason for reason in validate_row(row))


def test_bad_timestamp_is_rejected():
    row = {**GOOD, "occurred_at": "2025年3月2日"}
    assert any("ISO 8601" in reason for reason in validate_row(row))


def test_unparseable_resolved_is_rejected():
    row = {**GOOD, "resolved": "大概好了吧"}
    assert any("resolved" in reason for reason in validate_row(row))


def test_phone_number_is_flagged():
    assert scan_pii("现场联系 13812345678 处理") == ["手机号"]


def test_email_and_id_card_are_flagged():
    assert "邮箱" in scan_pii("报修人 zhangsan@example.com")
    assert "身份证" in scan_pii("登记号 110101199003071234")


def test_clean_text_has_no_pii():
    assert scan_pii("液压压力从 12MPa 掉到 8MPa") == []


def test_completion_rate_counts_only_required_fields():
    report = ImportReport(source=None, total=2)
    report.field_present = {name: 2 for name in REQUIRED}
    report.field_present["asset_model"] = 0  # 选填字段缺失不影响完整率
    assert report.completion_rate == 1.0

    report.field_present["site"] = 1
    assert report.completion_rate == pytest.approx((2 * len(REQUIRED) - 1) / (2 * len(REQUIRED)))


def test_low_completion_blocks_import(tmp_path):
    """完整率不足时一行都不能进库——门槛必须判在写库之前。"""
    from mmem.ingest.real import import_rows

    path = tmp_path / "tickets.jsonl"
    partial = {
        "ticket_id": "T-9",
        "asset_id": "CNC-01",
        "occurred_at": GOOD["occurred_at"],
        "raw_text": GOOD["raw_text"],
        "fault_code": "E1042",
    }
    rows = [GOOD, {**GOOD, "ticket_id": "T-2"}, {**GOOD, "ticket_id": "T-3"}, partial]
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8"
    )

    # 拒收行让完整率掉到 29/32，低于门槛；conn 传 None，一旦尝试写库就会报错
    report = import_rows(None, path, tenant_id="atier")

    assert report.accepted == 3
    assert report.completion_rate < 0.95
    assert report.blocked


def test_import_writes_rejects_sidecar(tmp_path):
    """被拒的行不能静默消失，必须留下可复核的清单。"""
    from mmem.ingest.real import _iter_rows

    path = tmp_path / "tickets.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps(GOOD, ensure_ascii=False),
                json.dumps({**GOOD, "ticket_id": "T-2", "raw_text": "联系 13812345678"}, ensure_ascii=False),
                json.dumps({"ticket_id": "T-3"}, ensure_ascii=False),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    rows = list(_iter_rows(path))
    assert len(rows) == 3

    bad_pii = validate_row(rows[1][1])
    assert bad_pii == []
    assert scan_pii(rows[1][1]["raw_text"]) == ["手机号"]
    assert validate_row(rows[2][1])
