-- Run once in the Supabase SQL editor. Only the backend uses this schema.
create schema if not exists scout;
revoke all on schema scout from public, anon, authenticated;
create table if not exists scout.sessions (
    id text primary key,
    data jsonb not null
);
create index if not exists scout_pending on scout.sessions ((data->>'agent_code'))
    where data->>'status' = 'awaiting_agent';
create table if not exists scout.agents (
    code text primary key,
    last_seen double precision not null default 0,
    stop boolean not null default false,
    fingerprint jsonb
);
alter table scout.sessions enable row level security;
alter table scout.agents enable row level security;
