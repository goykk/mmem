-- 治理与安全（W9）：站点作用域 + 受控脱敏

-- 租户与站点两级命名空间。经验来自事件，站点随之继承，检索入口按此强制过滤。
alter table experience add column if not exists site_id text;

update experience e
set site_id = ev.site_id
from event ev
where ev.event_id = e.source_event_id
  and e.site_id is null;

alter table experience alter column site_id set not null;

create index if not exists experience_scope_idx on experience (tenant_id, site_id, status);

-- 删除时需要对原文做不可逆脱敏，这与"事件只追加"并不冲突：
-- 审计要留痕，原始内容要消失。只开一条窄路——redacted_at 由空转非空的那一次，
-- 且内容必须真的被改写，防止借着脱敏的名义偷偷修订历史。
create or replace function event_immutable_guard() returns trigger
language plpgsql as $$
begin
    if tg_op = 'DELETE' then
        raise exception 'EVENT_APPEND_ONLY: 原始事件不可物理删除，请走 tombstone 链路'
            using errcode = 'restrict_violation';
    end if;

    if old.redacted_at is null and new.redacted_at is not null then
        if new.raw_text = old.raw_text
           and new.structured = old.structured
           and new.outcome = old.outcome
        then
            raise exception 'EVENT_REDACTION_NOOP: 标记了脱敏但内容未改写'
                using errcode = 'restrict_violation';
        end if;

        -- 脱敏只允许改写内容三列；站点、时间、设备、幂等键等仍属不可变列，
        -- 不能借这一次 UPDATE 顺带修订。
        if (new.event_id, new.tenant_id, new.site_id, new.asset_id, new.occurred_at,
            new.recorded_at, new.source, new.idempotency_key, new.content_hash)
           is distinct from
           (old.event_id, old.tenant_id, old.site_id, old.asset_id, old.occurred_at,
            old.recorded_at, old.source, old.idempotency_key, old.content_hash)
        then
            raise exception 'EVENT_APPEND_ONLY: 脱敏只能改写内容列，不可修改站点、时间、设备或幂等键'
                using errcode = 'restrict_violation';
        end if;

        return new;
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
