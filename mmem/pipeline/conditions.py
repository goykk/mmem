"""可求值条件 DSL。

计划书里那条硬规定——"条件必须可求值，不接受模糊的自然语言条件"——
落地就是这个模块：条件只能是字段谓词的组合，任何无法求值的写法直接报错。
报错不是故障，是让条目落人工队列的信号。
"""

from __future__ import annotations

from typing import Any

OPS = {
    "eq": lambda actual, expected: actual == expected,
    "ne": lambda actual, expected: actual != expected,
    "in": lambda actual, expected: actual in expected,
    "contains": lambda actual, expected: expected in actual,
    "exists": lambda actual, expected: actual is not None,
    "gte": lambda actual, expected: actual is not None and actual >= expected,
    "lte": lambda actual, expected: actual is not None and actual <= expected,
    "prefix": lambda actual, expected: isinstance(actual, str) and actual.startswith(expected),
}

# exists 不需要比较值，其余操作符缺 value 视为条件不完整
_VALUE_OPTIONAL = {"exists"}


class ConditionError(ValueError):
    """条件不可求值。调用方应当把条目送人工队列，而不是猜一个默认值。"""


def validate(condition: Any, path: str = "trigger") -> None:
    if not isinstance(condition, dict):
        raise ConditionError(f"{path}: 条件必须是对象，收到 {type(condition).__name__}")

    if set(condition) == {"all"} or set(condition) == {"any"}:
        key = next(iter(condition))
        children = condition[key]
        if not isinstance(children, list) or not children:
            raise ConditionError(f"{path}.{key}: 必须是非空数组")
        for index, child in enumerate(children):
            validate(child, f"{path}.{key}[{index}]")
        return

    if not {"field", "op"} <= set(condition):
        raise ConditionError(f"{path}: 缺少 field 或 op")

    op = condition["op"]
    if op not in OPS:
        raise ConditionError(f"{path}: 不支持的操作符 {op!r}")

    if op not in _VALUE_OPTIONAL and "value" not in condition:
        raise ConditionError(f"{path}: 操作符 {op!r} 缺少 value")

    extra = set(condition) - {"field", "op", "value"}
    if extra:
        raise ConditionError(f"{path}: 存在无法求值的多余字段 {sorted(extra)}")


def evaluate(condition: dict, context: dict[str, Any]) -> bool:
    """按条件判断一条经验是否适用于当前工单。缺失字段一律视为不匹配。"""
    if "all" in condition:
        return all(evaluate(child, context) for child in condition["all"])
    if "any" in condition:
        return any(evaluate(child, context) for child in condition["any"])

    field = condition["field"]
    if field not in context:
        return False
    actual = context[field]
    expected = condition.get("value")

    try:
        return bool(OPS[condition["op"]](actual, expected))
    except TypeError as exc:
        raise ConditionError(f"条件 {condition!r} 与上下文类型不匹配: {exc}") from exc
