-- 检索层（W8）：打分与分档需要的两个属性
-- decay_class 决定时间衰减的半衰期（计划书表 10），risk_level 决定风险惩罚与强制确认。

alter table experience
    add column if not exists decay_class text not null default 'fault_mode';

alter table experience drop constraint if exists experience_decay_class_check;
alter table experience add constraint experience_decay_class_check
    check (decay_class in ('device_param', 'fault_mode', 'field_tip'));

alter table entity
    add column if not exists risk_level text not null default 'normal';

alter table entity drop constraint if exists entity_risk_level_check;
alter table entity add constraint entity_risk_level_check
    check (risk_level in ('normal', 'high'));

create index if not exists experience_status_idx on experience (tenant_id, status, valid_to);
