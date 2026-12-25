-- Bots he named by coin (Bybit doesn't reveal the Bot ID of a new bot).
create table if not exists public.overwatch_manual (open_id text primary key, symbol text not null, side text not null check (side in ('long','short')), created_at timestamptz not null default now());
alter table public.overwatch_manual enable row level security;
revoke all on public.overwatch_manual from anon, authenticated;
grant select, insert, update, delete on public.overwatch_manual to service_role;
-- Telegram details for the backup sender: encrypted in the vault, only used if backup is switched on.
alter table public.overwatch_config add column if not exists backup boolean not null default false,
  add column if not exists last_ok timestamptz, add column if not exists last_error text;
create or replace function public.telegram_backup_set(token text, chat text) returns void
language plpgsql security definer set search_path = '' as $$
declare v text := json_build_object('token', token, 'chat', chat)::text; i uuid;
begin
  if not (select backup from public.overwatch_config where id = 1) then return; end if;
  select id into i from vault.secrets where name = 'telegram_backup';
  if i is null then perform vault.create_secret(v, 'telegram_backup');
  elsif (select decrypted_secret from vault.decrypted_secrets where id = i) is distinct from v then perform vault.update_secret(i, v); end if;
end $$;
create or replace function public.telegram_backup_get() returns json
language sql security definer set search_path = '' as $$
  select s.decrypted_secret::json from vault.decrypted_secrets s, public.overwatch_config c where s.name = 'telegram_backup' and c.id = 1 and c.backup;
$$;
revoke all on function public.telegram_backup_set(text, text), public.telegram_backup_get() from public, anon, authenticated;
grant execute on function public.telegram_backup_set(text, text), public.telegram_backup_get() to service_role;
