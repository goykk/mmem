-- 写入管线（W5–W6）：抽取 → 对齐 → 候选检索
-- 三张表分开存，是为了让每一步都能单独重跑、单独看状态，
-- 而不是把整条管线塞进一个 jsonb 里。

-- ---------------------------------------------------------------- 实体词典

create table if not exists entity (
    entity_id      text primary key,
    tenant_id      text not null,
    entity_type    text not null
                   check (entity_type in ('asset_model', 'fault_code', 'part', 'action')),
    canonical_name text not null,
    aliases        text[] not null default '{}',
    status         text not null default 'confirmed'
                   check (status in ('confirmed', 'candidate', 'merged')),
    merged_into    text references entity (entity_id),
    created_at     timestamptz not null default now(),
    unique (tenant_id, entity_type, canonical_name)
);

create index if not exists entity_alias_idx on entity using gin (aliases);
create index if not exists entity_lookup_idx on entity (tenant_id, entity_type);

-- ---------------------------------------------------------------- 抽取结果

create table if not exists extraction (
    extraction_id  uuid primary key,
    tenant_id      text not null,
    event_id       uuid not null unique references event (event_id),
    schema_version text not null,
    status         text not null
                   check (status in ('ok', 'needs_human', 'rejected')),
    payload        jsonb,
    aligned        jsonb not null default '{}'::jsonb,
    match_key      text,
    has_history    boolean,
    error          jsonb,
    attempts       int not null default 1,
    extracted_at   timestamptz not null default now()
);

create index if not exists extraction_match_key_idx
    on extraction (tenant_id, match_key, status);
create index if not exists extraction_status_idx on extraction (tenant_id, status);

-- ---------------------------------------------------------------- 候选匹配

create table if not exists candidate_match (
    match_id              uuid primary key,
    tenant_id             text not null,
    extraction_id         uuid not null references extraction (extraction_id) on delete cascade,
    matched_extraction_id uuid not null references extraction (extraction_id) on delete cascade,
    match_key             text not null,
    similarity            real not null default 0,
    reason                text,
    created_at            timestamptz not null default now(),
    unique (extraction_id, matched_extraction_id)
);

-- ---------------------------------------------------------------- 人工队列

create table if not exists review_queue (
    queue_id    bigserial primary key,
    tenant_id   text not null,
    kind        text not null
                check (kind in ('extraction_schema', 'extraction_failed', 'entity_candidate')),
    ref_type    text not null,
    ref_id      text not null,
    reason      text not null,
    payload     jsonb not null default '{}'::jsonb,
    status      text not null default 'open'
                check (status in ('open', 'resolved', 'dismissed')),
    created_at  timestamptz not null default now(),
    resolved_at timestamptz
);

create index if not exists review_queue_open_idx
    on review_queue (tenant_id, status, kind);

-- ---------------------------------------------------------------- 轨迹

create table if not exists pipeline_trace (
    trace_id  bigserial primary key,
    tenant_id text not null,
    event_id  uuid not null,
    stage     text not null,
    status    text not null,
    detail    jsonb not null default '{}'::jsonb,
    at        timestamptz not null default now()
);

create index if not exists pipeline_trace_event_idx
    on pipeline_trace (tenant_id, event_id, at);
