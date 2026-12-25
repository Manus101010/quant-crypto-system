-- Bybit's own movers for the idea finder. Filled only when the scanner asks.
create table if not exists public.bybit_board (id int primary key check (id = 1), data jsonb, data_at timestamptz, error text, updated_at timestamptz not null default now());
alter table public.bybit_board enable row level security;
revoke all on public.bybit_board from anon, authenticated;
grant select, insert, update on public.bybit_board to service_role;
create or replace function public.refresh_bybit_board() returns void language sql security definer set search_path = '' as $$
  select net.http_post(url := 'https://eljnamoglnoazoxigqzf.supabase.co/functions/v1/bybit-board',
    headers := jsonb_build_object('Content-Type','application/json','x-region','ap-southeast-2','x-watch-secret',(select decrypted_secret from vault.decrypted_secrets where name = 'bybit_eye_watch_secret')),
    body := '{}'::jsonb, timeout_milliseconds := 60000);
$$;
revoke all on function public.refresh_bybit_board() from public, anon, authenticated;
grant execute on function public.refresh_bybit_board() to service_role;
