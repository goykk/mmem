"""权限分级。

计划书表 4：一线只读与反馈，专家可裁决争议，管理员可删除，三者的边界在接口层强制。
这里的"接口层"就是这些 guard 函数——所有对外动作都必须先过它们，
而不是指望调用方自觉。越权与跨域一律拒绝并进审计。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg

from ..config import settings
from ..ingest.events import record_audit

ENGINEER = "engineer"
EXPERT = "expert"
MANAGER = "manager"
ADMIN = "admin"

ROLES = (ENGINEER, EXPERT, MANAGER, ADMIN)

PERMISSIONS: dict[str, frozenset[str]] = {
    ENGINEER: frozenset({"search", "feedback", "mark_inapplicable"}),
    EXPERT: frozenset({"search", "feedback", "judge_dispute", "merge_entity", "raise_confidence"}),
    MANAGER: frozenset({"report"}),
    ADMIN: frozenset({"search", "delete", "export", "audit_query"}),
}


class PermissionDenied(Exception):
    """角色不具备该动作权限。"""


class ScopeViolation(Exception):
    """请求的作用域与主体不符。"""


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    site_id: str
    actor: str
    role: str

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"未知角色: {self.role}")


def permissions_of(role: str) -> frozenset[str]:
    return PERMISSIONS.get(role, frozenset())


def can(principal: Principal, permission: str) -> bool:
    return permission in permissions_of(principal.role)


def _audit_denial(
    principal: Principal,
    *,
    action: str,
    target_type: str,
    target_id: str | None,
    rule_hit: str,
    detail: dict[str, Any],
) -> None:
    """安全事件用独立连接落库。

    越权与跨域的记录不能跟着业务事务一起回滚——被拒绝的操作往往紧接着就是 rollback，
    如果审计也回滚了，等于什么都没记。
    """
    with psycopg.connect(settings.database_url, autocommit=True) as audit_conn:
        record_audit(
            audit_conn,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            rule_hit=rule_hit,
            review_required=True,
            detail=detail,
        )


def require(
    conn: psycopg.Connection,
    principal: Principal,
    permission: str,
    *,
    target_type: str = "system",
    target_id: str | None = None,
) -> None:
    """越权直接拒绝，并留下审计——被拒绝的尝试本身也是安全事件。"""
    if can(principal, permission):
        return

    _audit_denial(
        principal,
        action="authz.denied",
        target_type=target_type,
        target_id=target_id,
        rule_hit=f"role={principal.role}",
        detail={"permission": permission, "site_id": principal.site_id},
    )
    raise PermissionDenied(f"角色 {principal.role} 无权执行 {permission}")


def guard_scope(
    conn: psycopg.Connection,
    principal: Principal,
    *,
    tenant_id: str,
    site_id: str | None = None,
    target_type: str = "query",
    target_id: str | None = None,
) -> None:
    """租户与站点两级作用域。任何一条不匹配都拒绝，不做"尽力而为"的降级。"""
    if tenant_id == principal.tenant_id and (site_id is None or site_id == principal.site_id):
        return

    _audit_denial(
        principal,
        action="scope.violation",
        target_type=target_type,
        target_id=target_id,
        rule_hit="tenant_site_isolation",
        detail={
            "requested_tenant": tenant_id,
            "requested_site": site_id,
            "principal_tenant": principal.tenant_id,
            "principal_site": principal.site_id,
        },
    )
    raise ScopeViolation(
        f"作用域不匹配：请求 {tenant_id}/{site_id}，主体 {principal.tenant_id}/{principal.site_id}"
    )


def describe_matrix() -> dict[str, Any]:
    return {role: sorted(permissions_of(role)) for role in ROLES}
