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

WATCH at 4, ROLLING OVER at 6 with a structure break. Two reads in a row to escalate, three
calm reads to relax. Closed candles only. Shorts use mirrored prices, so one set of rules.

**All thresholds are untested starting points.** `ret_1h` and `ret_3h` (plus = good for the
trade) grade every read; `ai_verdict` on `bybit_alerts` lets us compare Claude with the scoring.
Earlier research (docs/edge_fix) found no profitable rollover signal, so this is context, not edge.

AI wording (`utils/overwatch_ai.py`): Sonnet 5.6 on a change, Haiku 5.5 on the 30 minute update,
hard cap 0.25 USD a day, numbers checked against the data, rule written text as backup.
`overwatch_config.live = false` logs without sending. Bitcoin liquidation clusters are our own
estimate from open interest with guessed leverage, not CoinGlass.
