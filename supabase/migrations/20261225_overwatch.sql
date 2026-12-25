-- Overwatch, the trade analyst. Service role only. live=false means it logs but sends nothing.
create table if not exists public.overwatch_config (id int primary key check (id = 1), live boolean not null default false);
insert into public.overwatch_config (id) values (1) on conflict do nothing;
create table if not exists public.overwatch_state (
  trade_id text primary key, symbol text not null, side text not null, state text not null,
  pending text, pending_n int not null default 0, calm_n int not null default 0, peak_pnl numeric not null default 0,
  last_text text, last_msg_at timestamptz, last_shock_at timestamptz, updated_at timestamptz not null default now()
);
create table if not exists public.overwatch_log (
  id bigint generated always as identity primary key, trade_id text not null, symbol text not null, side text not null,
  at timestamptz not null, price numeric not null, state text not null, raw text not null, score int not null,
  votes jsonb not null, facts jsonb not null, sent text, ret_1h numeric, ret_3h numeric
);
create index if not exists overwatch_log_ungraded on public.overwatch_log (at) where ret_3h is null;
alter table public.bybit_alerts add column if not exists kind text, add column if not exists facts jsonb,
  add column if not exists ai_verdict text, add column if not exists ai_text text, add column if not exists ai_cost numeric;
alter table public.overwatch_config enable row level security;
alter table public.overwatch_state enable row level security;
alter table public.overwatch_log enable row level security;
revoke all on public.overwatch_config, public.overwatch_state, public.overwatch_log from anon, authenticated;
grant select, insert, update, delete on public.overwatch_config, public.overwatch_state, public.overwatch_log to service_role;
