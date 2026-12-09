"""基线集合。"""

from .b0_full_context import FullContextBaseline
from .b1_rag import RagBaseline

__all__ = ["FullContextBaseline", "RagBaseline"]
