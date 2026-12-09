from datetime import datetime, timezone

from mmem.pipeline.extract import EventRecord, RuleExtractor


def _record(**overrides) -> EventRecord:
    base = dict(
        event_id="ev-1",
        tenant_id="demo",
        asset_id="CNC-01",
        occurred_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
        raw_text="液压压力不足，拆检发现密封圈老化。",
        structured={"asset_model": "X-200", "batch": "B2024Q3", "fault_code": "e1042", "actions": ["replace-seal-kit"]},
        outcome={"resolved": True, "duration_min": 55, "parts": ["seal-kit-x200"]},
    )
    base.update(overrides)
    return EventRecord(**base)


def test_rule_extraction_produces_valid_payload():
    result = RuleExtractor().extract(_record())
    assert result.ok, result.errors
    payload = result.payload
    assert payload["event_elements"]["fault_code"] == "E1042"
    assert payload["result_signal"]["closed"] is True
    assert payload["candidate_experiences"][0]["action_sequence"] == ["replace-seal-kit"]


def test_trigger_is_evaluable_and_scoped_to_asset_batch():
    payload = RuleExtractor().extract(_record()).payload
    predicates = payload["candidate_experiences"][0]["trigger"]["all"]
    fields = {p["field"] for p in predicates}
    assert fields == {"asset_model", "batch", "fault_code"}


def test_missing_fault_code_goes_to_human():
    result = RuleExtractor().extract(_record(structured={"actions": ["replace-seal-kit"]}))
    assert not result.ok
    assert any("缺少故障码" in e for e in result.errors)


def test_missing_actions_goes_to_human():
    result = RuleExtractor().extract(_record(structured={"fault_code": "E1042", "actions": []}))
    assert not result.ok
    assert any("缺少处置动作" in e for e in result.errors)


def test_blank_symptom_goes_to_human():
    result = RuleExtractor().extract(_record(raw_text="   "))
    assert not result.ok
    assert any("现象描述为空" in e for e in result.errors)


def test_malformed_fault_code_fails_schema():
    result = RuleExtractor().extract(_record(structured={"fault_code": "故障", "actions": ["a"]}))
    assert not result.ok
    assert any("fault_code" in e for e in result.errors)
