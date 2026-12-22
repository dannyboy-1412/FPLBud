-- Accounts on the paid plan. Not a profiles column: users can update their own profile row.
-- RLS has no policy, so browsers cannot read or write it. Managed by scripts/paid_account.py.
set search_path = fpl, public;
create table if not exists paid_accounts (
  user_id       uuid primary key references auth.users(id) on delete cascade,
  paid_until    timestamptz,                   -- null means no end date
  created_at    timestamptz not null default now()
);
alter table paid_accounts enable row level security;
