---
name: trade-check
description: Give Manus a quick read on his open Bybit trade, or one he is thinking about. Use for "how is my trade", a bot screenshot, or a coin and side.
---
1. Read `bybit_state` (snapshot: `fresh` is a bot he has not given an ID for, `bots` have full detail), the newest `overwatch_state` row, and `overwatch_log` for the path. Check the times: say how old the reading is.
2. If he sent a screenshot of a bot that is not named yet, add it to `overwatch_manual` (open_id, symbol, side), then `select run_overwatch()`.
3. Lead with P&L in percent, price, Overwatch's state and the price that would change its mind.
4. Always cover the stop. With a Bot ID, say what is set: Stop Loss price or %, and Trailing Stop with the profit or loss it would close at. Without one, say you cannot see it. To set one: All Trading Bots, TP/SL under the bot, switch Stop Loss from USDT to %, enter 20. Never tell him to type a price inside the grid's range, Bybit refuses it. Well in profit: All Trading Bots, Trailing Stop (its own button, not in TP/SL); it counts from when it is switched on. Bybit has no way for us to set either.
5. Never open, change or close a trade. Never give running losses, deposits or balances: use percent or R.
6. If a chart rule and the money disagree, the money wins. A trade past 25% down is Get out.
