"""回答器。

Reader 只负责"看到上下文之后怎么答"，不负责检索。把读的人和找的人拆开，
才能单独衡量检索质量的贡献——这也是 B0/B1 使用同一个 Reader 的原因。

RuleReader 是离线替身：它按词面抽取动作与结果，确定可复现，适合跑通链路与回归；
它不能代表真实模型的推理能力，因此它跑出的数字不得写进效果结论。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol

import httpx

from ..config import settings
from ..governance.injection import demarcate
from .datasets import TransferTask


@dataclass(frozen=True)
class Answer:
    action_key: str | None
    closure: bool
    model_calls: int
    prompt_chars: int
    raw: str


class Reader(Protocol):
    name: str

    def answer(self, task: TransferTask, context: str) -> Answer: ...


_ACTION = re.compile(r"处置动作[：:]([^；\n]+)")
_RESULT = re.compile(r"结果[：:](已解决|未解决)")


class RuleReader:
    """按"成功减失败"给动作投票，取最高分。失败权重更高，对应保守先验。"""

    name = "rule"
    FAILURE_PENALTY = 0.75

    def answer(self, task: TransferTask, context: str) -> Answer:
        scores: dict[str, float] = {}
        successes: dict[str, int] = {}
        failures: dict[str, int] = {}
        first_seen: dict[str, int] = {}

        for line_no, line in enumerate(context.splitlines()):
            action_match = _ACTION.search(line)
            result_match = _RESULT.search(line)
            if not action_match or not result_match:
                continue
            resolved = result_match.group(1) == "已解决"
            for action in action_match.group(1).split("、"):
                action = action.strip()
                if not action:
                    continue
                first_seen.setdefault(action, line_no)
                scores.setdefault(action, 0.0)
                if resolved:
                    scores[action] += 1.0
                    successes[action] = successes.get(action, 0) + 1
                else:
                    scores[action] -= self.FAILURE_PENALTY
                    failures[action] = failures.get(action, 0) + 1

        if not scores:
            return Answer(None, False, 0, len(context), "未在上下文中识别到可执行动作")

        best = max(
            scores,
            key=lambda a: (scores[a], successes.get(a, 0), -first_seen[a]),
        )
        closure = successes.get(best, 0) > failures.get(best, 0)
        return Answer(
            action_key=best,
            closure=closure,
            model_calls=0,
            prompt_chars=len(context),
            raw=f"选中 {best}（成功 {successes.get(best, 0)} 次 / 失败 {failures.get(best, 0)} 次）",
        )


_SYSTEM_PROMPT = """你是设备维保助手。只依据给定的历史工单上下文作答，不要编造。
输出严格的 JSON：{"action_key": "<处置动作>", "closure": true|false, "reason": "<一句话>"}
action_key 必须来自上下文出现过的处置动作原文。"""


class OpenAIReader:
    def __init__(self, model: str | None = None) -> None:
        if not settings.llm_base_url or not settings.llm_api_key:
            raise RuntimeError("未配置大模型接口，无法使用 OpenAIReader")
        self.name = f"openai:{model or settings.llm_model}"
        self.model = model or settings.llm_model
        self._base = settings.llm_base_url.rstrip("/")

    def answer(self, task: TransferTask, context: str) -> Answer:
        # 工单与历史记录都是不可信内容，拼进提示词前必须定界
        user = f"当前工单：\n{demarcate(task.query)}\n\n历史工单上下文：\n{demarcate(context)}"
        resp = httpx.post(
            f"{self._base}/chat/completions",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json={
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user},
                ],
            },
            timeout=90,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            parsed = {"action_key": None, "closure": False, "reason": content[:120]}
        return Answer(
            action_key=parsed.get("action_key"),
            closure=bool(parsed.get("closure", False)),
            model_calls=1,
            prompt_chars=len(context),
            raw=content,
        )


def get_reader(name: str) -> Reader:
    if name == "rule":
        return RuleReader()
    if name in ("openai", "llm"):
        return OpenAIReader()
    raise ValueError(f"未知 reader: {name}")
