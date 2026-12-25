-- Alerts wait here until the scanner's monitor sends them to its Telegram chat.
create table if not exists public.bybit_alerts (
  id bigint generated always as identity primary key,
  key text not null,
  text text not null,
  created_at timestamptz not null default now(),
  delivered_at timestamptz
);
alter table public.bybit_alerts enable row level security;
revoke all on public.bybit_alerts from anon, authenticated;
grant select, insert, update, delete on public.bybit_alerts to service_role;
alter table public.bybit_state add column if not exists error_since timestamptz;
