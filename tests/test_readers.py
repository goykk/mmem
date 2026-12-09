from mmem.eval.datasets import TransferTask
from mmem.eval.readers import RuleReader

TASK = TransferTask(
    task_id="T-1",
    query="液压压力不足",
    site="S1",
    asset_id="CNC-01",
    asset_model="X-200",
    batch="B2024Q3",
    fault_code="E1042",
    expected_action="replace-seal-kit",
    expected_closure=True,
)


def _line(asset: str, action: str, resolved: bool) -> str:
    return f"设备 {asset}（型号 X-200，批次 B2024Q3）；处置动作：{action}；结果：{'已解决' if resolved else '未解决'}"


def test_rule_reader_prefers_action_with_more_successes():
    context = "\n".join(
        [
            _line("CNC-01", "replace-seal-kit", True),
            _line("CNC-02", "replace-seal-kit", True),
            _line("CNC-01", "tighten-fitting", False),
        ]
    )
    answer = RuleReader().answer(TASK, context)
    assert answer.action_key == "replace-seal-kit"
    assert answer.closure is True


def test_rule_reader_demotes_repeated_failures():
    """两次失败要压过两次成功——保守先验，宁可少推一条。"""
    context = "\n".join(
        [
            _line("CNC-03", "replace-seal-kit", False),
            _line("CNC-03", "replace-seal-kit", False),
            _line("CNC-03", "clean-valve-screen", True),
        ]
    )
    answer = RuleReader().answer(TASK, context)
    assert answer.action_key == "clean-valve-screen"


def test_rule_reader_without_evidence_abstains():
    answer = RuleReader().answer(TASK, "设备 CNC-01 故障码 E1042，无历史处置记录。")
    assert answer.action_key is None
    assert answer.closure is False
