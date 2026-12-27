# Quantcore: notes for any Claude (chat or Claude Code)

Signal only. Never place, change or close a trade; the Bybit key stays Read-Only.
Manus trades short futures grid bots on Bybit by hand. Plain English, short, no dashes.

- `monitor.py`: GitHub Actions loop. Scans, sends Telegram, answers replies (`utils/tg_commands.py`, `utils/bybit_eye.py`).
- Ideas: `desk/bybit_board.py` (Bybit's own movers through the Supabase function `bybit-board`) to `desk/grid_ideas.py`, `agents/`. Sent 7am, 3:30pm, 7pm on his clock (`config.TRAVEL`), or when he sends "ideas".
- Open trades: `supabase/functions/bybit-eye` (every minute: account and money guard) and `supabase/functions/overwatch` (every 5 minutes, or at once when he names a bot). Details: `docs/OVERWATCH.md`.
- Bybit has no "list my bots" call. A pasted Bot ID shows everything; a coin name shows only the chart and P&L.
- Bybit blocks US servers, so anything that needs Bybit goes through Supabase (region ap-southeast-2).
- Edge functions are deployed as a one line import pinned to a commit of this public repo. After a merge, redeploy them and restart the monitor workflow.
- Tests: `python -m pytest -q` and `node --experimental-strip-types --test supabase/functions/*/core.test.ts`.
- Grid ideas tested about break even. Never present them, or Overwatch's chart calls, as proven.
- Start with `docs/HANDOVER.md` (where things stand, what is next). Past decisions: `docs/DECISIONS.md`. Routines: `/ship`, `/trade-check`, `/idea-review`.
- Plan first: for anything bigger than a small fix, show him the plan and check it before building.
- This repo is public. Never commit keys, balances or anything personal.
