-- A chart based Get out needs two reads in a row.
alter table public.overwatch_state add column if not exists exit_seen boolean not null default false;
