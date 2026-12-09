"""检索层：条件过滤、打分、输出契约。"""

from .contract import (
    TIER_CHECK,
    TIER_DIRECT,
    TIER_ORDER,
    TIER_REFERENCE,
    assign_tier,
    humanize,
)
from .scoring import HALF_LIFE_DAYS, WEIGHTS, Parts, compute, match_ratio
from .service import Candidate, Evidence, SearchResult, direct_hit, has_any_direct, search

__all__ = [
    "TIER_CHECK",
    "TIER_DIRECT",
    "TIER_ORDER",
    "TIER_REFERENCE",
    "Candidate",
    "Evidence",
    "HALF_LIFE_DAYS",
    "Parts",
    "SearchResult",
    "WEIGHTS",
    "assign_tier",
    "compute",
    "direct_hit",
    "has_any_direct",
    "humanize",
    "match_ratio",
    "search",
]
