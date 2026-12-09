-- 衰减与变更触发失效（W10）
-- 没有真实变更记录时的退化方案：用"同一动作从连续成功变成连续失败"的时间断点
-- 近似一次工程变更，再据此批量置失效。

create table if not exists change_signal (
    signal_id        bigserial primary key,
    tenant_id        text        not null,
    site_id          text        not null,
    asset_model      text        not null,
    fault_code       text        not null,
    action_key       text        not null,
    change_at        timestamptz not null,
    successes_before int         not null,
    failures_after   int         not null,
    status           text        not null default 'detected'
                     check (status in ('detected', 'applied', 'dismissed')),
    affected         int         not null default 0,
    created_at       timestamptz not null default now(),
    unique (tenant_id, site_id, asset_model, fault_code, action_key, change_at)
);

create index if not exists change_signal_scope_idx
    on change_signal (tenant_id, site_id, status);

-- 事件导致的失效与"被新做法取代"是两码事，状态要分开
alter table experience drop constraint if exists experience_status_check;
alter table experience add constraint experience_status_check
    check (status in ('active', 'superseded', 'disputed', 'retracted', 'invalidated'));

alter table review_queue drop constraint if exists review_queue_kind_check;
alter table review_queue add constraint review_queue_kind_check
    check (kind in ('extraction_schema', 'extraction_failed', 'entity_candidate',
                    'conflict_arbitration', 'change_review'));
