# Where Quantcore stands (27 Dec 2026)

Read this first in a new thread. Update it when something here stops being true.

**The goal:** one team. Quantcore reads Bybit and sends ideas 3 times a day; Overwatch watches whatever Manus opens, whoever's idea it was. He places every trade himself.

## Working now
- Ideas at 7am, 3:30pm, 7pm on his clock (`config.TRAVEL`), or when he texts `ideas`. Own message, newest one pinned.
- Overwatch: every 5 minutes. Money guard: every minute, warns at 10, 15, 20, 25% down.
- When it cannot read a bot it says NOT WATCHING and repeats until it can (`docs/OVERWATCH.md`). Live since 27 Dec 19:25 (PR 39).
- `team` lists every agent and its job (`agents/roster.py`).
- New bot: he types the coin and side (`BTC short`) or pastes the Bot ID. Guessed coin buttons were tried three times, were wrong each time, and are gone. Do not bring them back.

## Learned the hard way
- Messages are no protection overnight: a fast move can finish a bot in about half an hour. Only a stop inside Bybit works then.
- Get out used to go on and off all day and became noise. It now holds while he is 5% or more down.
- Never talk him out of a warning. Say what the numbers are and how old they are.
- Bybit's API cannot set or edit TP/SL on a running bot, and cannot list his bots.

## Going back from PR 39
Do not just redeploy the old `bybit-eye` (34c94a8): it crashes on the `purse._pot` note the new one saves. Deploy `b1f1756f7903aa786414ec15a43a6ae48cdd1d02` instead (the old version that ignores it). Old `overwatch` is f952554.

## Agents and market conditions
Dusk works when Bitcoin's trend is up or mixed, Vesper only up, Ricochet only mixed, Tailwind only when longs are allowed. Quiet in the wrong market is correct, not a fault.

## Built, not live yet: protecting profit (28 Dec)
Waiting for his yes. Merge, redeploy `bybit-eye` and `overwatch`, restart the monitor.
- Half profit and "now losing" warnings repeat after a best 5 points higher.
- Trailing Stop message once a bot has been 12% up, suggesting 7% (a guess, `TRAIL_AT` and `TRAIL_PCT`).
- Stops are worded as Stop Loss 20% (unit %). Overwatch reads % and Trailing Stops.
- 10pm on his clock: says once if an open bot has neither stop, or if it can't see.
- Two broken levels is Get out from 10% down (was 5%). Between 5 and 10 it says Rolling over.
Going back after it is live: deploy both functions at `95327d4c061eb87153fb60344a87ea0f0f2bb968`
(the versions live on 28 Dec) and revert the merge for the Python side.

## Next, in order (one at a time)
1. Normal positions, with a daily loss limit.
2. Grading on Bybit prices. Judge the ideas after 60 are graded. Coins missing from MEXC are not graded yet (PLAYSOUT): use Bybit candles.
3. Bybit's liquidation feed (`allLiquidation`), last. Tested 27 Dec: it connects from Supabase; no liquidations heard on 9 coins in two 55 second listens. Log it silently while a trade is open, and only let it message him if the log shows it warns early.

Tidy: `bybit-probe` and `bybit-reach-test` are test functions, safe to delete once 3 is settled.

## Tested and rejected
- A 4h green, red, chop zone filter (like Pumponomics) on 701 past ideas: no gain.
- Working out the coin from P&L moves: not reliable.
