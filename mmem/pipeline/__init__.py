"""写入管线：抽取 → 对齐 → 候选检索。"""

from .runner import EventOutcome, PipelineRunner

__all__ = ["EventOutcome", "PipelineRunner"]
