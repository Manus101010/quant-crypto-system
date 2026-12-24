# The agent team

The signal pipeline as a named team: one specialist per setup, each in the same harness,
all feeding one checker, then the writer and the grader. Deterministic Python agents, no
LLM calls: they run every few hours on free GitHub runners and give the same answer for
the same chart. Signal only: nothing places an order.

## Org tree

```
                         team (agents/team.py, the controller)
                                        |
   +--------+--------+----------+-------+-----+----------+
   |        |        |          |             |          |
  Dusk   Vesper   Ricochet   Undertow      Tipover    Tailwind      six specialists
   |        |        |          |             |          |          (one job each)
   +--------+--------+----------+------+------+----------+
                                       |
                              Sentinel (the checker)         every idea, no exceptions
                                       |
                         +-------------+-------------+
                         |                           |
                  Herald (the writer)         Ledger (the grader)
                  trade + grid sections       grades every idea, scorecards,
                  "Dusk · Short ZEC"          weekly lines in the morning brief
```

Priority on a coin found by two agents in one run:
Dusk > Vesper > Ricochet > Undertow > Tipover > Tailwind.

## The harness (agents/base.py)

* `Idea`: agent, coin, side, kind (`trade` or `grid`), entry, stop, target or range
  low/high, grids, leverage, trail, max hold, timeframe, why (one plain English line),
  score, evidence (the agent's research stats), created_at, data_as_of.
* `SpecialistAgent`: name, job (one sentence), timeframes, regimes it may trade in,
  `hunt(market) -> [Idea]`, `self_check(idea) -> [problems]`, research reference and stats.
  Shared validators in every self check: stop on the right side, stop distance inside
  the agent's band (1% to 60%), prices fresh within the agent's limit, setup not older
  than its limit, coin on the Bybit perp list.
* `Market`: one per run. Candles per coin and timeframe, live prices, the movers board,
  the BTC trend and the long gate, the open book, each fetched at most once and shared,
  so six agents cost no more exchange calls than the old pipeline.

## The specialists

| Agent | One job | Inputs and tools | Own validators | Research (stats) |
|---|---|---|---|---|
| Dusk | Short the coin that ran up, went quiet and slips to the bottom of its daily range (Distribution Short, daily) | daily candles, BTC daily trend; `skills/new_setups.detect` (DIST), `trade_digest.plan_for` | trailing distance present, TP below entry; BTC not DOWN | skills/new_setups.py, docs/edge_fix/shorts.md, research/ds_practical: n 669, PF 2.24, +0.366R; 6h late entry PF 2.06, +0.30R, t 4.10 |
| Vesper | The same pattern on the 4h chart, only while BTC's daily trend is UP (DS4) | complete 4h candles, BTC daily; `new_setups.detect_4h`, `triggers/scan4h.py` | 4h trailing distance present; regime UP | research/always_on: BTC UP out of sample n 616, PF 1.34 vs random 1.00, t 2.87 |
| Ricochet | Short a sharp relief bounce in a coin below its 200 day once it loses steam (Downtrend Bounce Fade) | daily candles, BTC daily; `new_setups.detect` (FADE) | target present, at least 1R of room left; regime MIXED | research/families: n 415, PF 1.63, +0.099R |
| Undertow | Short grid on a top loser STILL DUMPING | movers board (1h + 4h); `grid_ideas.classify`, `grid_ideas.size` (guard.check_grid) | stop beyond the range top, entry inside the range | research/movers: PF 1.35 2023 to 2026, t about 1.2 (weak) |
| Tipover | Short grid on a top gainer ROLLING OVER with the 4h turned | movers board; same tools | as Undertow; 4h turned | research/movers: PF 1.06 to 1.88, under 70 trades |
| Tailwind | Long grid on a top gainer STILL RUNNING, long gate open only | movers board, `utils.breadth.long_gate`; same tools | stop below the range bottom | research/movers: break even 2023 to 2026 |

The trade agents find their setups at the scans (the daily scan and the 4h scan arm a
quiet trigger, the monitor fires it); at each message slot `hunt()` turns every fired
signal waiting for a message into an Idea, with levels from the price now
(`trade_digest.plan_for`, unchanged). No rule was changed.

## Sentinel, the checker (agents/sentinel.py)

Every idea passes through Sentinel. It returns approved and blocked, each block with plain
English reasons. Every block is logged and stored in app_state `sentinel:<YYYY-MM-DD>`
(counts plus the last 200 blocks with agent, coin, stage and reasons) for audit.

| Rule | What it checks |
|---|---|
| R1 switched off | agent switched off by hand, or its setup deactivated (Validation page) |
| R2 self check | the agent's own validators (above) |
| R3 schema | every field the message needs |
| R4 trade risk | the planned position (planned_position) loses at most 25% of the margin at the stop, slip and fees included, and liquidation sits beyond the stop. (An "entry vs live price" check was removed: the entry is the live price, and a move past the plan's validity is already a skip in trade_digest.plan_for.) |
| R5 stop | correct side, 1% to 60% from the entry; trade TP on the right side |
| R6 grid risk | stop beyond the range edge, liquidation beyond the stop at the stated leverage, worst case at the stop <= 25% of the margin, leverage 3x to 5x, margin <= the position margin |
| R7 regime | the BTC trend the setup formed in (when recorded) is one the agent trades in; Tailwind only with the long gate open |
| R8 stale | prices no older than the agent's limit (2h trades, 1h grids) |
| R9 basket cap | a signal fired over the daily basket cap is paper only |
| R10 already in | coin has an open trade (grids: or an armed trigger) |
| R11 one per coin | one idea per coin per run, by priority |
| R12 repeat grid | same coin and state already sent in the last 24h |
| R13 caps | per Sydney fire day and direction <= FIRE_CAP_PER_DIR_PER_DAY (3); Vesper <= DS4_MAX_SHORTS_PER_DAY (2); grids <= 3 per message (best score); open trades you took + new <= MAX_OPEN_POSITIONS |
| R14 track record | last 20 graded ideas average below -0.2R (at least 10 graded): a warning line and PAPER ONLY. Never switches an agent off (that stays manual, like DECAY_WATCH_MANUAL_ONLY) |

Stages: the **arm stage** (R1, R2, R5, R6, R7) runs in `triggers/scan.py` (Dusk,
Ricochet) and `triggers/scan4h.py` (Vesper) before a signal is armed and fails OPEN (the
message stage checks again). The **message stage** runs all rules. Blocked trades are
listed as "Held back by Sentinel". A block that can clear by the next slot (open positions
cap, stale or missing data, a failed check, no live price) is TRANSIENT: the trade stays
pending and is offered again at the next slot until trade_digest.MAX_AGE_H (30h), and its
held line is shown once. Every other block is PERMANENT and the trade is marked skipped.

The optional LLM desk (`DESK_ENABLED`, off) is only a hook here (`second_opinion`): it may
block, never add, and its failure never blocks anything. It is not wired on.

## Herald, the writer (agents/herald.py)

Writes the trade and grid sections from approved ideas only, with the existing text
(`trade_digest.card` / `wrap`, `grid_ideas.render`) and the agent name first:
"🔴 Dusk · Short ZEC", "1. 🔻 Undertow · XYZ: Short grid". Sentinel warnings (paper
only) go under the idea. Records for `trade_digest.deliver` (send at most once, PR #19)
and grid ideas for `grid_ideas.record` (dedupe and grading, PR #21) are unchanged.

## Ledger, the grader (agents/ledger.py)

Trades are graded by the existing tracker (`triggers/outcomes`) on the plan the message
sent; grids by `grid_ideas.grade_due`. Ledger keeps a scorecard per agent (n, win rate,
average R, last 20) and adds "Team last 7 days" to the morning brief, one line per agent
with graded ideas: R and win rate only, never account dollars.

## Isolation

* Each specialist runs on its own: one raising never stops the others or the message. The
  error is logged and told on Telegram at most once per agent per day.
* A board failure silences only the grid agents; the trade agents never need it.
* If the controller itself fails, `triggers/autoscan._sections` builds the message with the
  pre-team path (`trade_digest.prepare` + `grid_ideas.section`) and says so once a day.
* The arm stage fails open; Sentinel fails closed per idea at the message stage.

## Switching an agent off (manual only)

* Any agent: set the secret `AGENTS_OFF` to a comma list, e.g. `AGENTS_OFF=Tailwind,Tipover`,
  or set app_state `agents:off` to a JSON list, e.g. `["Tailwind"]` (no redeploy needed).
* Dusk, Vesper, Ricochet: switching their setup off on the Validation page also stops them
  arming (`triggers/scan.effective_deactivated`).
* Turn it back on by removing the name. Sentinel never switches an agent off by itself.
