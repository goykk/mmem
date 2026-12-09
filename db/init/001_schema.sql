-- 设备维保经验记忆系统 · P0 schema
-- 核心约束：原始事件只追加，不修改，不物理删除；其余全部从它派生。
-- 这条约束换来的是可重放：抽取逻辑改了，可以拿原始事件重跑，而不必相信旧结论。

create extension if not exists vector;
create extension if not exists pg_trgm;

-- ---------------------------------------------------------------- 租户

create table if not exists tenant (
    tenant_id   text primary key,
    name        text        not null,
    created_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------- 事件（唯一真源）

create table if not exists event (
    event_id        uuid        primary key,
    tenant_id       text        not null references tenant (tenant_id),
    site_id         text        not null,
    asset_id        text        not null,
    occurred_at     timestamptz not null,
    recorded_at     timestamptz not null default now(),
    source          text        not null,
    raw_text        text        not null,
    structured      jsonb       not null default '{}'::jsonb,
    outcome         jsonb       not null default '{}'::jsonb,
    ingest_status   text        not null default 'received'
                    check (ingest_status in ('received', 'extracted', 'needs_human', 'rejected')),
    idempotency_key text        not null,
    content_hash    text        not null,
    redacted_at     timestamptz,
    tombstoned_at   timestamptz,
    unique (tenant_id, idempotency_key)
);

create index if not exists event_asset_time_idx
    on event (tenant_id, asset_id, occurred_at desc);
create index if not exists event_fault_code_idx
    on event (tenant_id, (structured ->> 'fault_code'));
create index if not exists event_raw_text_trgm_idx
    on event using gin (raw_text gin_trgm_ops);

-- 不可变守卫：内容列一律禁止 UPDATE，任何 DELETE 直接拒绝。
-- 允许变更的列只有 ingest_status / tombstoned_at / redacted_at 三个治理字段。
create or replace function event_immutable_guard() returns trigger
language plpgsql as $$
begin
    if tg_op = 'DELETE' then
        raise exception 'EVENT_APPEND_ONLY: 原始事件不可物理删除，请走 tombstone 链路'
            using errcode = 'restrict_violation';
    end if;

    if (new.event_id, new.tenant_id, new.site_id, new.asset_id, new.occurred_at,
        new.recorded_at, new.source, new.raw_text, new.structured, new.outcome,
        new.idempotency_key, new.content_hash)
       is distinct from
       (old.event_id, old.tenant_id, old.site_id, old.asset_id, old.occurred_at,
        old.recorded_at, old.source, old.raw_text, old.structured, old.outcome,
        old.idempotency_key, old.content_hash)
    then
        raise exception 'EVENT_APPEND_ONLY: 原始事件内容不可修改，请新增事件并在经验层做取代'
            using errcode = 'restrict_violation';
    end if;

    return new;
end;
$$;

drop trigger if exists event_immutable on event;
create trigger event_immutable
    before update or delete on event
    for each row execute function event_immutable_guard();

-- ---------------------------------------------------------------- 检索切片（B1 基线索引）

create table if not exists doc_chunk (
    chunk_id    uuid        primary key,
    tenant_id   text        not null,
    event_id    uuid        not null references event (event_id),
    ordinal     int         not null default 0,
    text        text        not null,
    embedding   vector(1024) not null,
    char_count  int         not null default 0,
    created_at  timestamptz not null default now()
);

create index if not exists doc_chunk_tenant_event_idx on doc_chunk (tenant_id, event_id);
create index if not exists doc_chunk_embedding_idx
    on doc_chunk using hnsw (embedding vector_cosine_ops);

-- ---------------------------------------------------------------- 删除与审计

create table if not exists tombstone (
    tombstone_id bigserial primary key,
    tenant_id    text        not null,
    target_type  text        not null,
    target_id    text        not null,
    requested_by text        not null,
    reason       text,
    cascade      jsonb       not null default '{}'::jsonb,
    created_at   timestamptz not null default now()
);

create index if not exists tombstone_target_idx on tombstone (tenant_id, target_type, target_id);

create table if not exists audit_log (
    audit_id        bigserial primary key,
    tenant_id       text        not null,
    actor           text        not null,
    action          text        not null,
    target_type     text        not null,
    target_id       text,
    rule_hit        text,
    review_required boolean     not null default false,
    detail          jsonb       not null default '{}'::jsonb,
    at              timestamptz not null default now()
);

create index if not exists audit_target_idx on audit_log (tenant_id, target_type, target_id);
