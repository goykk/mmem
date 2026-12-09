"""治理层：权限、作用域、删除链路、注入防护、争议裁决。"""

from .arbitration import resolve_dispute
from .authz import (
    ADMIN,
    ENGINEER,
    EXPERT,
    MANAGER,
    ROLES,
    PermissionDenied,
    Principal,
    ScopeViolation,
    can,
    describe_matrix,
    guard_scope,
    require,
)
from .deletion import PurgeReport, purge_event
from .injection import UNTRUSTED_CLOSE, UNTRUSTED_OPEN, demarcate, looks_injected, sanitize

__all__ = [
    "ADMIN",
    "ENGINEER",
    "EXPERT",
    "MANAGER",
    "ROLES",
    "PermissionDenied",
    "Principal",
    "PurgeReport",
    "ScopeViolation",
    "UNTRUSTED_CLOSE",
    "UNTRUSTED_OPEN",
    "can",
    "demarcate",
    "describe_matrix",
    "guard_scope",
    "looks_injected",
    "purge_event",
    "require",
    "resolve_dispute",
    "sanitize",
]
