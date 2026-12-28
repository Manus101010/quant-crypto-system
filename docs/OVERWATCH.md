# Overwatch, the trade analyst

Watches trades Manus already has open on Bybit (grid bots added with `/addbot`, and normal
positions). Advice only: there is no code here that can open, change or close a trade.

`pg_cron` (every 5 min) runs the Supabase function `overwatch` in Sydney: public Bybit data +
the snapshot `bybit-eye` saved. Six helpers vote, the lead sets a state, everything is logged
in `overwatch_log`. Messages go into `bybit_alerts`; the monitor words and sends them.

| Helper | Votes (max) | What counts against the trade |
|---|---|---|
| Structure | 3 | lower high, then a 15m close under the last swing low (5m only: 1) |
| Trend 15m | 2 | two closes past the Bollinger midline or EMA20 slope against (SAR or EMA cross only: 1) |
| 1h and 4h | 2 | 1 each: midline lost, or SAR flipped with no slope left |
| Candles | 1 | rejection wick, engulfing or shrinking candles, only near the high |
| Volume and flow | 1 | climax, push on weaker volume, or open interest building against the trade |
| Bitcoin | 2 | sudden move against (1 if the coin is trading on its own), or trend against |
| Relative strength | 2 | fading 1, lost 2, after removing the coin's usual share of Bitcoin's move |
| Grid | 2 | 25% / 40% of peak profit given back |
| Overheated and late entry | 4 | 1h RSI and bands, blow off volume, got in 3+ ATR past the 15m midline and losing. Counts for WATCH only |

WATCH at 4, ROLLING OVER at 6 with a structure break. Two reads in a row to escalate, three
calm reads to relax. Closed candles only. Shorts use mirrored prices, so one set of rules.

**All thresholds are untested starting points.** `ret_1h` and `ret_3h` (plus = good for the
trade) grade every read; `ai_verdict` on `bybit_alerts` lets us compare Claude with the scoring.
Earlier research (docs/edge_fix) found no profitable rollover signal, so this is context, not edge.

AI wording (`utils/overwatch_ai.py`): Sonnet 5.6 on a change, Haiku 5.5 on the 30 minute update,
hard cap 0.25 USD a day, numbers checked against the data, rule written text as backup.
`overwatch_config.live = false` logs without sending. Bitcoin liquidation clusters are our own
estimate from open interest with guessed leverage, not CoinGlass.

## New grid bots
Bybit has no call that lists bots or gives a new Bot ID. `bybit-eye` instead compares the money in
the Trading Bot account with the bots it knows (`unnamed`), dates it from the funding history, and
asks which coin it is (type `CATI long`). P&L then comes from the money in the bot. Liquidation,
range and entry need the Bot ID (paste it, or `/addbot`).

A percent is only worked out for a bot without a Bot ID when it is certainly the only one. The
funding history moves are kept (`bybit_state.purse._pot`) and replayed in order, so closing one bot
and opening the next counts as one.

## Not watching
Anything that cannot be read is said out loud (`watch` and `blindness` in `bybit-eye/core.ts`):
an unreadable Bot ID, two or more bots without one, an amount or history Bybit does not show. Said
on the second bad minute, then hourly, or every 15 minutes if the last reading was 10% down or
worse, and once when it is back. Warning levels and best profit are kept, and follow a bot to its
pasted Bot ID. Overwatch keeps its last read, marked old: a Get out is never dropped for want of
a figure.

Known limits: if one of two unnamed bots closes, which one is unknown until the other's ID is
pasted or both close. Adding money to, or taking profit out of, a bot without an ID looks like
another move and can make it "not watched".

## What happens when something breaks
| Breaks | Then |
|---|---|
| Account reader or Overwatch stops | the scanner says so once, and again when it is back (`health`) |
| Scanner (GitHub) stops | `bybit-eye` sends messages itself after 5 minutes, if `overwatch_config.backup` is on |
| Claude, credit or cap | plain wording, with a note once a day |
| Bybit hiccup or "too many visits" | four tries over two addresses, then reported; old prices are refused |
| Bybit API key nearly expired | warning at 14 and 3 days |

## First replay (25 Dec 2026, `research/overwatch_replay.mts`)
21 coins, 3 days, exact rules, prices only (no open interest, flow, entry or P&L helpers).
- **The verdict did not predict the next 3 hours.** With the 1h trend: HEALTHY +0.16%, WATCH +0.45%,
  ROLLING OVER +0.41% on average. ROLLING OVER beat holding to 6h in 9 of 17 simulated trades.
- **Overheated did flag bigger swings:** a move of 3%+ against the trade within 3h happened 27% of the
  time at score 0 and 50% at scores 2 and 3.
- Small, overlapping sample from one market mood, coins picked with hindsight. Not proof either way.
So he describes, he doesn't forecast. Don't tune on this sample; retest on 30+ days first.


## Stops

Bybit has no API to set or change TP/SL or Trailing Stop on a running bot (site only), so nothing
here can do it, even with a trading key. On Bybit's All Trading Bots page each bot has two buttons:
TP/SL and Trailing Stop.

- **Stop Loss 20%**: TP/SL, switch the unit from USDT to %. His hard limit is 25%. Never tell him to
  type a price inside the grid's range: Bybit refuses it.
- **Trailing Stop**: a % drop from the bot's highest value (the whole bot, not the profit). It counts
  from when it is switched on, not from an earlier best (seen on FIGHT, 28 Dec, one bot).
  `bybit-eye` suggests it once a bot has been 12% up, at 7% (`TRAIL_AT`, `TRAIL_PCT` in
  `bybit-eye/core.ts`). Both numbers are a guess from very few trades.
- At 10pm on his clock the scanner says once if an open bot has neither, or if it cannot see
  because there is no Bot ID (`bedtime` in `utils/bybit_eye.py`).

## Get out on broken levels

Two broken levels is Get out from 10% down. Between 5% and 10% down it is Rolling over (was Get out
from 5% until 28 Dec). The 25% limit is unchanged.
