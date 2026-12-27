---
name: ship
description: Put a finished, tested Quantcore change live and prove it is running. Use after any code change to this repo that Manus has agreed to.
---
1. Run every test in CLAUDE.md. Any failure: stop and fix it.
2. Branch from main, open one pull request, merge it.
3. If anything under `supabase/functions/<name>` changed, redeploy that function to Supabase project `eljnamoglnoazoxigqzf` with the Supabase connector. `index.ts` is one line: `import "https://raw.githubusercontent.com/Manus101010/quant-crypto-system/<full commit sha>/supabase/functions/<name>/index.ts";` with `verify_jwt` false (each function checks its own secret). Pin to a real commit, never a branch.
4. If any Python changed, start `monitor.yml` on main, then cancel the older run. Only one may stay running. Avoid the 10 minutes before a message slot (7am, 3:30pm, 7pm his time).
5. Prove it: the new monitor run is in progress; `bybit_state.updated_at` moved in the last 2 minutes and `error` is empty; with a trade open, `overwatch_state.updated_at` moved in the last 6 minutes.
6. Tell him in two or three plain sentences what changed for him. Say what you could not check.
