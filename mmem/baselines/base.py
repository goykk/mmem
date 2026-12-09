"""基线的公共接口。

所有基线的唯一区别是"怎么找到上下文"；回答与判分完全共用，
这样四个基线之间的差距才只反映检索机制本身。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..eval.datasets import TransferTask


@dataclass(frozen=True)
class Retrieved:
    text: str
    source_event_id: str | None
    score: float


@dataclass(frozen=True)
class Retrieval:
    items: tuple[Retrieved, ...]
    latency_ms: float
    context_text: str
    truncated: bool = False

    @property
    def context_chars(self) -> int:
        return len(self.context_text)

    @property
    def source_event_ids(self) -> list[str]:
        return [item.source_event_id for item in self.items if item.source_event_id]


class Baseline(Protocol):
    key: str
    label: str

    def retrieve(self, task: TransferTask) -> Retrieval: ...
