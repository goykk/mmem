-- 经验通道（W7）：双时间、取代链、争议对
-- 经验不物理删除：被取代时写 valid_to 与 superseded_by，争议时双方都标记 disputed。
-- valid_from 是"做法在世界上开始成立的时间"，recorded_at 是"系统记录到它的时间"，两者不可混用。

create table if not exists experience (
    experience_id        uuid primary key,
    tenant_id            text not null,
    source_event_id      uuid not null references event (event_id),
    source_extraction_id uuid references extraction (extraction_id),
    trigger              jsonb not null,
    trigger_key          text not null,
    action_key           text not null,
    action_sequence      jsonb not null,
    expected_effect      text,
    valid_from           timestamptz not null,
    valid_to             timestamptz,
    recorded_at          timestamptz not null default now(),
    status               text not null
                         check (status in ('active', 'superseded', 'disputed', 'retracted')),
    confidence           numeric(4, 3) not null default 0.500,
    superseded_by        uuid references experience (experience_id),
    unique (tenant_id, source_event_id)
);

create index if not exists experience_lookup_idx
    on experience (tenant_id, trigger_key, status);
create index if not exists experience_valid_idx
    on experience (tenant_id, valid_from, valid_to);

-- 一次处置结果就是一条证据。经验本身不可改，改的是证据集与由它推导出的置信度。
create table if not exists experience_outcome (
    outcome_id    bigserial primary key,
    experience_id uuid not null references experience (experience_id) on delete cascade,
    event_id      uuid not null references event (event_id),
    result        text not null check (result in ('resolved', 'unresolved', 'rework')),
    occurred_at   timestamptz not null,
    recorded_at   timestamptz not null default now(),
    unique (experience_id, event_id)
);

-- 冲突不合并，单独留一条关系，检索时才能说出"另有 N 条相反记录"
create table if not exists conflict_pair (
    conflict_id bigserial primary key,
    tenant_id   text not null,
    left_id     uuid not null references experience (experience_id),
    right_id    uuid not null references experience (experience_id),
    relation    text not null check (relation in ('supersede', 'dispute')),
    rule_hit    text not null,
    created_at  timestamptz not null default now(),
    unique (left_id, right_id)
);

create index if not exists conflict_pair_left_idx on conflict_pair (left_id);
create index if not exists conflict_pair_right_idx on conflict_pair (right_id);

-- 人工队列增加"冲突仲裁"这一类：规则判不了的条件交叠要有人接手
-- 约束取值必须是全量超集：迁移每次都会重跑，写窄了会把后续迁移写入的行判为非法
alter table review_queue drop constraint if exists review_queue_kind_check;
alter table review_queue add constraint review_queue_kind_check
    check (kind in ('extraction_schema', 'extraction_failed', 'entity_candidate',
                    'conflict_arbitration', 'change_review'));
