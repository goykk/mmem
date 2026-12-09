"""条件交叠判定。

术语表里的"条件覆盖率"在这里落地：两条经验的适用条件有没有交集、是不是完全相同。
判定只做能做到的部分——遇到 `any` 组合或 `contains` 这类无法静态求交的写法，
明确返回"无法判定"，交给人工仲裁，而不是猜一个结果。
猜错的代价是系统稳定地推荐错误做法。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

IDENTICAL = "identical"
OVERLAPS = "overlaps"
DISJOINT = "disjoint"
UNDECIDABLE = "undecidable"


class CannotCompare(ValueError):
    """条件含无法静态求交的写法。"""


@dataclass(frozen=True)
class Domain:
    """一个谓词允许取值的集合。"""

    kind: str  # any | exact | not | range | prefix
    values: frozenset[Any] = frozenset()
    low: Any = None
    high: Any = None
    prefix: str = ""


def _domain(predicate: dict[str, Any]) -> Domain:
    op = predicate["op"]
    value = predicate.get("value")
    if op == "eq":
        return Domain("exact", frozenset([value]))
    if op == "in":
        return Domain("exact", frozenset(value))
    if op == "ne":
        return Domain("not", frozenset([value]))
    if op == "exists":
        return Domain("any")
    if op == "gte":
        return Domain("range", low=value)
    if op == "lte":
        return Domain("range", high=value)
    if op == "prefix":
        return Domain("prefix", prefix=str(value))
    raise CannotCompare(f"操作符 {op!r} 无法静态求交")


def _in_range(value: Any, domain: Domain) -> bool:
    if domain.low is not None and value < domain.low:
        return False
    if domain.high is not None and value > domain.high:
        return False
    return True


def _comparable(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return True
    return (isinstance(a, (int, float)) and isinstance(b, (int, float))) or (
        isinstance(a, str) and isinstance(b, str)
    )


def intersects(left: Domain, right: Domain) -> bool | None:
    """两个谓词能否同时成立。None 表示静态判定不了。"""
    if left.kind == "any" or right.kind == "any":
        return True

    if left.kind == "exact" and right.kind == "exact":
        return bool(left.values & right.values)
    if left.kind == "exact" and right.kind == "not":
        return any(v not in right.values for v in left.values)
    if right.kind == "exact" and left.kind == "not":
        return any(v not in left.values for v in right.values)
    if left.kind == "exact" and right.kind == "range":
        return any(_in_range(v, right) for v in left.values)
    if right.kind == "exact" and left.kind == "range":
        return any(_in_range(v, left) for v in right.values)
    if left.kind == "exact" and right.kind == "prefix":
        return any(str(v).startswith(right.prefix) for v in left.values)
    if right.kind == "exact" and left.kind == "prefix":
        return any(str(v).startswith(left.prefix) for v in right.values)

    if left.kind == "not" and right.kind == "not":
        return True
    if left.kind == "not" and right.kind == "range":
        excluded = next(iter(left.values), None)
        if excluded is None:
            return True
        if right.low is not None and right.high is not None and right.low == right.high == excluded:
            return False
        return _comparable(excluded, right.low) and _comparable(excluded, right.high)
    if right.kind == "not" and left.kind == "range":
        return intersects(right, left)

    if left.kind == "range" and right.kind == "range":
        lows = [v for v in (left.low, right.low) if v is not None]
        highs = [v for v in (left.high, right.high) if v is not None]
        if not lows or not highs:
            return True
        for low in lows:
            for high in highs:
                if not _comparable(low, high):
                    return None
        return max(lows) <= min(highs)

    if left.kind == "prefix" and right.kind == "prefix":
        return left.prefix.startswith(right.prefix) or right.prefix.startswith(left.prefix)

    # prefix 与 not、prefix 与 range 这类组合没有可靠的静态答案
    return None


def _dump(node: Any) -> str:
    return json.dumps(node, ensure_ascii=False, sort_keys=True)


def canonical_leaf(predicate: dict[str, Any]) -> dict[str, Any]:
    value = predicate.get("value")
    if isinstance(value, list):
        value = sorted(value, key=_dump)
    return {"field": predicate["field"], "op": predicate["op"], "value": value}


def conjuncts(condition: dict[str, Any]) -> list[dict[str, Any]]:
    """把嵌套的 all 摊平。含 any 的条件无法做逐字段求交。"""
    if "any" in condition:
        raise CannotCompare("条件含 any 组合，无法逐字段求交")
    if "all" in condition:
        flat: list[dict[str, Any]] = []
        for child in condition["all"]:
            flat.extend(conjuncts(child))
        return flat
    return [condition]


def _structural(condition: Any) -> Any:
    """含 any 时的兜底归一：内部排序，保证同一结构得到同一个键。"""
    if "all" in condition:
        return {"all": sorted((_structural(c) for c in condition["all"]), key=_dump)}
    if "any" in condition:
        return {"any": sorted((_structural(c) for c in condition["any"]), key=_dump)}
    return canonical_leaf(condition)


def trigger_key(condition: dict[str, Any]) -> str:
    """条件指纹。与 relation 的"完全相同"口径保持一致：先摊平 all 再比。"""
    try:
        node: Any = sorted((canonical_leaf(p) for p in conjuncts(condition)), key=_dump)
    except CannotCompare:
        node = _structural(condition)
    return hashlib.sha1(_dump(node).encode("utf-8")).hexdigest()


def relation(left: dict[str, Any], right: dict[str, Any]) -> str:
    """identical / overlaps / disjoint / undecidable。"""
    try:
        left_preds = conjuncts(left)
        right_preds = conjuncts(right)
    except CannotCompare:
        return UNDECIDABLE

    left_canon = sorted((_dump(canonical_leaf(p)) for p in left_preds))
    right_canon = sorted((_dump(canonical_leaf(p)) for p in right_preds))
    if left_canon == right_canon:
        return IDENTICAL

    grouped_left: dict[str, list[dict[str, Any]]] = {}
    for predicate in left_preds:
        grouped_left.setdefault(predicate["field"], []).append(predicate)
    grouped_right: dict[str, list[dict[str, Any]]] = {}
    for predicate in right_preds:
        grouped_right.setdefault(predicate["field"], []).append(predicate)

    shared = set(grouped_left) & set(grouped_right)
    if not shared:
        # 约束在不同字段上，彼此独立 → 一定存在同时满足的取值
        return OVERLAPS

    uncertain = False
    for field in shared:
        for a in grouped_left[field]:
            for b in grouped_right[field]:
                try:
                    verdict = intersects(_domain(a), _domain(b))
                except CannotCompare:
                    return UNDECIDABLE
                if verdict is False:
                    return DISJOINT
                if verdict is None:
                    uncertain = True
    return UNDECIDABLE if uncertain else OVERLAPS
