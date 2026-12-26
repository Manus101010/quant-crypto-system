-- Money guard for every bot from its first minute; levels broken so far; an instant first read.
alter table public.bybit_state add column if not exists purse jsonb not null default '{}'::jsonb;
alter table public.overwatch_state add column if not exists breaks int not null default 0;
create or replace function public.run_overwatch() returns void language sql security definer set search_path = '' as $$
  select net.http_post(url := 'https://eljnamoglnoazoxigqzf.supabase.co/functions/v1/overwatch',
    headers := jsonb_build_object('Content-Type','application/json','x-region','ap-southeast-2','x-watch-secret',(select decrypted_secret from vault.decrypted_secrets where name = 'bybit_eye_watch_secret')),
    body := '{}'::jsonb, timeout_milliseconds := 60000);
$$;
revoke all on function public.run_overwatch() from public, anon, authenticated;
grant execute on function public.run_overwatch() to service_role;
