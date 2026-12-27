# Where Quantcore stands (27 Dec 2026)

Read this first in a new thread. Update it when something here stops being true.

**The goal:** one team. Quantcore reads Bybit and sends ideas 3 times a day; Overwatch watches whatever Manus opens, whoever's idea it was. He places every trade himself.

## Working now
- Ideas at 7am, 3:30pm, 7pm on his clock (Dublin until 6 Jan 2027, then Sydney), or when he texts `ideas`. Own message, newest one pinned.
- Overwatch: every 5 minutes. Money guard: every minute, warns at 10, 15, 20, 25% down.
- `team` lists every agent and its job (`agents/roster.py`).
- New bot: he types the coin and side (`BTC short`) or pastes the Bot ID. Guessed coin buttons were tried three times, were wrong each time, and are gone. Do not bring them back.

## Learned the hard way
- A bot with no stop was liquidated overnight in 34 minutes while his phone was on silent. Messages cannot protect him asleep; only a stop inside Bybit can.
- Get out went on and off about 40 times that day and became noise. It now holds while he is 5% or more down.
- Never talk him out of a warning. Say what the numbers are and how old they are.
- Bybit's API cannot set or edit TP/SL on a running bot, and cannot list his bots.

## Agents and market conditions
Dusk works when Bitcoin's trend is up or mixed, Vesper only up, Ricochet only mixed, Tailwind only when longs are allowed. Quiet in the wrong market is correct, not a fault.

## Next, in order
1. Bybit's liquidation feed (`allLiquidation`). Tested 27 Dec: it connects from Supabase; no liquidations heard on 9 coins in two 55 second listens. Log it silently while a trade is open, and only let it message him if the log shows it warns early.
2. Judge the ideas after 60 are graded. Coins missing from MEXC are not graded yet (PLAYSOUT): use Bybit candles.
3. Tidy: `bybit-probe` and `bybit-reach-test` are test functions, safe to delete once 1 is settled.

## Tested and rejected
- A 4h green, red, chop zone filter (like Pumponomics) on 701 past ideas: no gain.
- Working out the coin from P&L moves: not reliable.
