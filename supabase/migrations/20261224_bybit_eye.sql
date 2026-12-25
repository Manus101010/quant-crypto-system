-- Bybit read only watcher. Account data: service role only, never anon.
create table if not exists public.bybit_watch (
  bot_id text primary key,
  symbol text not null,
  price_above numeric,
  price_below numeric,
  max_hours numeric not null default 3,
  max_funding_pct_hr numeric not null default 0.3,
  active boolean not null default true,
  first_seen timestamptz not null default now()
);
create table if not exists public.bybit_state (
  id int primary key check (id = 1),
  snapshot jsonb,
  active_alerts jsonb not null default '[]',
  error text,
  updated_at timestamptz not null default now()
);
insert into public.bybit_state (id) values (1) on conflict do nothing;
alter table public.bybit_watch enable row level security;
alter table public.bybit_state enable row level security;
revoke all on public.bybit_watch, public.bybit_state from anon, authenticated;

create extension if not exists pg_net with schema extensions;
create extension if not exists pg_cron;
select vault.create_secret(encode(extensions.gen_random_bytes(32), 'hex'), 'bybit_eye_watch_secret')
where not exists (select 1 from vault.secrets where name = 'bybit_eye_watch_secret');
create or replace function public.bybit_eye_check(given text) returns boolean
language sql security definer set search_path = '' as $$
  select exists (select 1 from vault.decrypted_secrets
    where name = 'bybit_eye_watch_secret' and decrypted_secret = given);
$$;
revoke all on function public.bybit_eye_check(text) from public, anon, authenticated;
grant execute on function public.bybit_eye_check(text) to service_role;
