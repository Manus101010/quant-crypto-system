"""
The six specialists. Each is a thin wrapper over detection code that already exists and
was researched; none of them changes a rule. One agent, one job:

  Dusk      Distribution Short, daily       skills/new_setups.py (DIST)
  Vesper    Distribution Short, 4h          skills/new_setups.py (DIST4), triggers/scan4h.py
  Ricochet  Downtrend Bounce Fade, daily    skills/new_setups.py (FADE)
  Undertow  loser STILL DUMPING -> short grid               desk/movers + desk/grid_ideas
  Tipover   gainer ROLLING OVER, 4h turned -> short grid    desk/movers + desk/grid_ideas
  Tailwind  gainer STILL RUNNING -> long grid, long gate open only

The trade agents (Dusk, Vesper, Ricochet) find their setups at the scans (the scan arms a
quiet trigger, the monitor fires it) and hunt() turns each fired signal waiting for a
trade message into an Idea with set and forget levels from the price now
(trade_digest.plan_for, unchanged). detect() is the same rule the scan runs, exposed so
each agent can be tested on its own.

The grid agents hunt the movers board for their one state and size the grid with
grid_ideas.size (guard.check_grid), unchanged.
"""
from __future__ import annotations

import datetime as dt

from agents.base import GRID, TRADE, Idea, Market, SpecialistAgent, finite, log
from skills import new_setups as NS


def _first_sentence(s: str) -> str:
    s = (s or "").strip()
    i = s.find(". ")
    return s[: i + 1] if i > 0 else s


# ── trade agents ───────────────────────────────────────────────────────────────
class TradeAgent(SpecialistAgent):
    kind = TRADE
    side = "short"
    timeframe = "1d"

    def detect(self, df, btc_close, now=None) -> dict | None:
        """The research rule on the last closed bar (what the scan arms), or None."""
        hit = NS.latest(df, btc_close)
        return hit if hit and hit["label"] == self.setup_label else None

    def hunt(self, market: Market) -> list[Idea]:
        import trade_digest as td
        ideas = []
        for i, t in enumerate(market.pending_trades()):
            if t.get("setup_label") != self.setup_label:
                continue
            coin = t["symbol"].replace("-USD", "")
            px = market.price(t["symbol"])
            if px is None and td.age_hours(t, market.now) <= td.MAX_AGE_H:
                # no live price is a fetch problem, not a verdict: leave it pending for the
                # next slot (it is skipped once older than MAX_AGE_H, as before)
                market.unpriced.append((t["id"], coin, self.name))
                continue
            plan = td.plan_for(t, px) if px and td.age_hours(t, market.now) <= td.MAX_AGE_H else None
            if not plan:
                market.trade_skips.append((t["id"], coin, self.name))
                continue
            ideas.append(self._idea(t, plan, market, i))
        return ideas

    def _idea(self, t: dict, plan: dict, market: Market, order: int) -> Idea:
        import trade_digest as td
        cond = td._cond(t)
        pos = None
        try:
            from triggers.outcomes import planned_position
            pos = planned_position(plan["entry"], plan["stop"])
        except Exception:                          # noqa: BLE001
            pass
        return Idea(agent=self.name, coin=t["symbol"].replace("-USD", ""), side="short", kind=TRADE,
                    entry=plan["entry"], stop=plan["stop"], target=plan["target"],
                    trail=plan.get("trail"), max_hold=plan["max_hold"], max_hold_unit="days",
                    leverage=(pos or {}).get("leverage"), timeframe=self.timeframe,
                    why=_first_sentence(NS.DESCRIPTIONS.get(self.setup_label, "")),
                    score=float(t.get("composite") or 0), evidence=self.stats,
                    created_at=str(t.get("fired_at") or t.get("created_at") or ""),
                    data_as_of=market.price_time(t["symbol"]), symbol=t["symbol"], ref=t["id"],
                    regime=cond.get("btc_trend"), payload={"row": t, "plan": plan}, order=order)

    def arm_idea(self, symbol: str, entry: float, stop: float, now: dt.datetime,
                 regime: str | None = None, created_at: str | None = None) -> Idea:
        """An Idea for a signal about to be armed (Sentinel's arm stage)."""
        return Idea(agent=self.name, coin=symbol.replace("-USD", ""), side="short", kind=TRADE,
                    entry=entry, stop=stop, timeframe=self.timeframe, evidence=self.stats,
                    why=_first_sentence(NS.DESCRIPTIONS.get(self.setup_label, "")),
                    created_at=created_at or now.isoformat(timespec="seconds"),
                    data_as_of=now.isoformat(timespec="seconds"), symbol=symbol, regime=regime)

    def extra_checks(self, idea: Idea) -> list[str]:
        out = []
        if idea.kind != TRADE:
            out.append("not a trade")
        if idea.target is not None and finite(idea.target, idea.entry) and idea.target >= idea.entry:
            out.append("take profit is not below the entry")
        return out


class Dusk(TradeAgent):
    name = "Dusk"
    job = ("Short the coin that ran up hard, went quiet and is slipping to the bottom of its "
           "daily range (Distribution Short, daily).")
    setup_label = NS.DIST
    timeframes = ("1d",)
    regimes = frozenset({"UP", "MIXED"})          # the rule never fires with BTC DOWN
    max_stop_pct = 60.0                           # trade_digest.MAX_STOP (the scan caps arms at 50%)
    research = "skills/new_setups.py, docs/edge_fix/shorts.md, research/ds_practical"
    stats = ("MEXC perp universe n 669, PF 2.24, +0.366R; entered 6h late (as sent): "
             "held back data PF 2.06, +0.30R, t 4.10")

    def extra_checks(self, idea: Idea) -> list[str]:
        out = super().extra_checks(idea)
        if idea.ref is not None and not idea.trail:
            out.append("no trailing distance (needs the signal ATR)")
        return out


class Vesper(TradeAgent):
    name = "Vesper"
    job = ("Short the same Distribution pattern on the 4 hour chart, only while BTC's daily "
           "trend is UP (Distribution Short 4h).")
    setup_label = NS.DIST4
    timeframe = "4h"
    timeframes = ("4h", "1d BTC")
    regimes = frozenset({"UP"})
    max_stop_pct = 60.0
    research = "skills/new_setups.py (detect_4h), triggers/scan4h.py, research/always_on"
    stats = "BTC UP out of sample n 616, PF 1.34 vs random 1.00, t 2.87; in sample PF 1.81"

    def detect(self, df, btc_close, now=None) -> dict | None:
        return NS.latest_4h(df, btc_close, now)

    def extra_checks(self, idea: Idea) -> list[str]:
        out = super().extra_checks(idea)
        if idea.ref is not None and not idea.trail:
            out.append("no trailing distance (needs the 4h signal ATR)")
        return out


class Ricochet(TradeAgent):
    name = "Ricochet"
    job = ("Short a sharp relief bounce in a coin below its 200 day trend once the bounce "
           "loses steam (Downtrend Bounce Fade).")
    setup_label = NS.FADE
    timeframes = ("1d",)
    regimes = frozenset({"MIXED"})
    max_stop_pct = 60.0
    research = "skills/new_setups.py, research/families/REPORT*.md"
    stats = "liquid coins n 415, PF 1.63, +0.099R (not re-tested at the 6h delay: needs 1R of room)"

    def extra_checks(self, idea: Idea) -> list[str]:
        out = super().extra_checks(idea)
        if idea.ref is not None:
            if idea.target is None:
                out.append("no target (the 20 EMA)")
            elif finite(idea.entry, idea.stop, idea.target) and \
                    idea.entry - idea.target < idea.stop - idea.entry:
                out.append("less than 1R of room left to the target")
        return out


# ── grid agents ────────────────────────────────────────────────────────────────
class GridAgent(SpecialistAgent):
    kind = GRID
    state: str = ""
    mover_side: str = ""                          # "gainer" or "loser"
    timeframes = ("1h", "4h")
    max_data_age = dt.timedelta(hours=1)          # the board is on 1h candles
    max_signal_age = dt.timedelta(hours=1)

    def candidates(self, board: dict, market: Market) -> list[tuple]:
        from desk import grid_ideas
        cands, _, _ = grid_ideas.classify(board, longs_ok=self._longs_ok(market))
        return [(r, m) for r, m in cands if r.get("state") == self.state]

    def _longs_ok(self, market: Market) -> bool:
        return market.grid_long_gate if self.needs_long_gate else False

    def hunt(self, market: Market) -> list[Idea]:
        from desk import grid_ideas
        board = market.board()
        inv, mmr = grid_ideas._investment(), grid_ideas._mmr()
        ideas = []
        for i, (r, mode) in enumerate(self.candidates(board, market)):
            levs = (grid_ideas.BOUNCE_LEVERAGES if (mode == "long" and not market.long_gate)
                    else grid_ideas.LEVERAGES)
            d = grid_ideas.plan_idea(r, mode, inv, mmr, levs)
            if not d:
                market.grid_skips.append((r["base"], grid_ideas.SIZE_FAIL))
                continue
            d["agent"] = self.name
            ideas.append(Idea(
                agent=self.name, coin=d["coin"], side=d["mode"], kind=GRID, entry=d["entry"],
                stop=d["stop"], target=d.get("tp"), lo=d["lo"], hi=d["hi"], grids=d["grids"],
                leverage=d["leverage"], max_hold=d["max_hold_h"], max_hold_unit="hours",
                timeframe="1h", why=d["why"], score=float(d.get("score") or 0),
                evidence=self.stats, created_at=board.get("t"), data_as_of=board.get("t"),
                regime=None, investment=d["investment"], worst_loss=d.get("worst_loss"),
                liq=d.get("liq"), payload=d, order=i))
        return ideas

    def extra_checks(self, idea: Idea) -> list[str]:
        out = []
        if idea.kind != GRID:
            out.append("not a grid")
            return out
        if not finite(idea.lo, idea.hi) or not idea.lo < idea.entry < idea.hi:
            out.append("entry is not inside the range")
        elif idea.short and not idea.stop > idea.hi:
            out.append("stop is not above the range top")
        elif not idea.short and not idea.stop < idea.lo:
            out.append("stop is not below the range bottom")
        if idea.payload.get("state") not in (None, self.state):
            out.append(f"state {idea.payload.get('state')} is not {self.state}")
        return out


class Undertow(GridAgent):
    name = "Undertow"
    job = "Short grid on a top loser that is STILL DUMPING (continuation)."
    state, mover_side, side = "STILL DUMPING", "loser", "short"
    research = "desk/movers.py, research/movers/run.py"
    stats = "STILL DUMPING short, 5% trail: PF 1.35 in 2023 to 2026, t about 1.2 (weak), failed in the 2021 bull"


class Tipover(GridAgent):
    name = "Tipover"
    job = "Short grid on a top gainer that is ROLLING OVER with the 4h turned (mean reversion)."
    state, mover_side, side = "ROLLING OVER", "gainer", "short"
    research = "desk/movers.py, research/movers/run.py"
    stats = ("ROLLING OVER with the 4h turned: PF 1.06 to 1.88 but under 70 trades; "
             "against a rising 4h it lost (PF 0.86)")

    def extra_checks(self, idea: Idea) -> list[str]:
        out = super().extra_checks(idea)
        if idea.payload.get("up4") is True:
            out.append("4h not turned")
        return out


class Tailwind(GridAgent):
    name = "Tailwind"
    job = ("Long grid on a top gainer that is STILL RUNNING, while the long gate is open or "
           "BTC's 4h is trending up (a bounce: then 3x max).")
    state, mover_side, side = "STILL RUNNING", "gainer", "long"
    needs_long_gate = True
    research = "desk/movers.py, research/movers/run.py, utils/breadth.long_gate"
    stats = "STILL RUNNING long, 5% trail: break even 2023 to 2026, worked only in the 2021 bull"

    def hunt(self, market: Market) -> list[Idea]:
        if not market.grid_long_gate:
            return []                             # the shut gate is a skip line, from Herald
        return super().hunt(market)


# Priority order: on a coin found by two agents in one run, the earlier one wins.
PRIORITY = ("Dusk", "Vesper", "Ricochet", "Undertow", "Tipover", "Tailwind")


def team() -> list[SpecialistAgent]:
    return [Dusk(), Vesper(), Ricochet(), Undertow(), Tipover(), Tailwind()]


def by_name() -> dict:
    return {a.name: a for a in team()}


def for_label(label: str | None) -> SpecialistAgent | None:
    for a in team():
        if a.setup_label and a.setup_label == label:
            return a
    return None


__all__ = ["Dusk", "Vesper", "Ricochet", "Undertow", "Tipover", "Tailwind", "PRIORITY",
           "team", "by_name", "for_label", "log"]
