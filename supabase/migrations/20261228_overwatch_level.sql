-- The price he was last told would change the view, so a break of it is always reported.
alter table public.overwatch_state add column if not exists level numeric;
