set search_path = fpl, public;
-- One row per question that is waiting for, or holding, an answer slot. Every API server counts
-- these, so the limit holds across servers. A server that dies stops renewing expires_at.
create table if not exists chat_slots (
  turn_id       bigint primary key references chat_turns(id) on delete cascade,
  active        boolean not null default false,
  charged       boolean not null default false,  -- whether a daily question is owed back
  queued_at     timestamptz not null default now(),
  expires_at    timestamptz not null
);
alter table chat_slots enable row level security;

-- News digests shared between users. result is null while the first asker is still searching.
create table if not exists chat_news_cache (
  key           text primary key,
  result        jsonb,
  searched_at   timestamptz not null default now(),
  expires_at    timestamptz not null
);
alter table chat_news_cache enable row level security;

-- Lookups made on every question, and the foreign keys a deleted chat has to check.
create index if not exists team_snapshots_owner_idx on team_snapshots (created_by, fetched_at desc);
create index if not exists chat_messages_turn_idx on chat_messages (turn_id);
create index if not exists chat_turns_thread_idx on chat_turns (thread_id);
create index if not exists chat_memory_proposals_thread_idx on chat_memory_proposals (thread_id);
create index if not exists chat_tool_calls_user_name_idx on chat_tool_calls (user_id, name, created_at) where user_id is not null;
