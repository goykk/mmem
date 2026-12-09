"""派生层维护：清空某个租户从原始事件算出来的所有结论。

原始事件与实体词典不动。改完抽取或判定规则后调用它，重跑即可得到新结论——
这就是"可重放"的具体入口。
"""

from __future__ import annotations

import psycopg

STEPS = (
    ("conflict_pair", "delete from conflict_pair where tenant_id = %s"),
    ("change_signal", "delete from change_signal where tenant_id = %s"),
    ("experience", "delete from experience where tenant_id = %s"),
    ("candidate_match", "delete from candidate_match where tenant_id = %s"),
    ("extraction", "delete from extraction where tenant_id = %s"),
    ("review_queue", "delete from review_queue where tenant_id = %s"),
    ("pipeline_trace", "delete from pipeline_trace where tenant_id = %s"),
)


def reset_derived(conn: psycopg.Connection, tenant_id: str) -> dict[str, int]:
    return {name: conn.execute(sql, (tenant_id,)).rowcount for name, sql in STEPS}
