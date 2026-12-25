"""
The team controller: specialists -> Sentinel -> Herald, with Ledger grading.

  compose(header)   one trade message (7am brief, 3:30pm, 7pm Sydney): every specialist
                    hunts on one shared Market, Sentinel checks every idea, Herald writes
                    the approved ones. Used by triggers/autoscan.py.
  vet_arms(rows)    Sentinel's arm stage for the daily scan (triggers/scan.py): Dusk and
                    Ricochet signals about to be armed.
  vet_ds4(...)      the same for Vesper's 4h scan (triggers/scan4h.py).

Isolation: each specialist runs on its own. One agent raising never stops the others or
the message; the error is logged and told on Telegram at most once per agent per day.
The arm stage fails OPEN (the message stage checks again); if compose itself fails,
autoscan falls back to the pre-team path so the message still goes out.

Signal only: nothing here places an order.
"""
from __future__ import annotations

import datetime as dt

from agents import herald, ledger
from agents.base import GRID, Idea, Market, log, utcnow
from agents.sentinel import Sentinel
from agents.specialists import for_label, team

HUNT_ORDER = ("Undertow", "Tipover", "Tailwind", "Dusk", "Vesper", "Ricochet")   # grids first:
# the trade prices are read last, so they are the freshest in the message (as before)


last_quiet = ""            # "nothing fits" text of the last run, for an empty message slot


def _quiet_text(market: Market, review) -> str:
    from desk import grid_ideas
    try:
        board = market.board()
    except Exception:                             # noqa: BLE001
        board = None
    why = [f"{i.coin} {i.side}: {rs[0]}." for i, rs in review.blocked if i.kind == GRID]
    return grid_ideas.quiet_text(board, why)


def _notice_failure(agent_name: str, exc: Exception, now: dt.datetime) -> None:
    """At most one Telegram notice per agent per day. Never raises."""
    try:
        from triggers import db as tdb
        key = f"agent_fail:{agent_name}:{now:%Y-%m-%d}"
        if tdb.get_state(key):
            return
        tdb.set_state(key, type(exc).__name__)
        from utils import telegram
        telegram.send_message(f"⚠️ {agent_name} failed ({type(exc).__name__}) and was left out of "
                              "this message. The other agents and the message are not affected.")
    except Exception as exc2:                     # noqa: BLE001
        log.warning("team: could not send the failure notice for %s (%s)", agent_name, exc2)


def hunt_all(market: Market, agents=None) -> tuple[list[Idea], dict]:
    """Every specialist hunts in isolation. Returns (ideas, {agent: error text})."""
    agents = agents if agents is not None else team()
    order = {n: k for k, n in enumerate(HUNT_ORDER)}
    ideas, errors = [], {}
    for agent in sorted(agents, key=lambda a: order.get(a.name, 99)):
        try:
            found = agent.hunt(market) or []
            log.info("team: %s found %d idea(s)", agent.name, len(found))
            ideas += found
        except Exception as exc:                  # noqa: BLE001
            errors[agent.name] = f"{type(exc).__name__}: {exc}"
            log.error("team: %s failed, left out of this run (%s)", agent.name, exc)
            _notice_failure(agent.name, exc, market.now)
    return ideas, errors


def compose(header: str = "Today's trades", *, now: dt.datetime | None = None,
            market: Market | None = None, agents=None, sentinel: Sentinel | None = None
            ) -> herald.Composition:
    """(trades text, recs, grid text, grid ideas) for one message slot."""
    market = market or Market(now)
    ledger.grade(market.now)
    ideas, _ = hunt_all(market, agents)
    sentinel = sentinel or Sentinel(ledger=ledger.Ledger(), second_opinion=_second_opinion())
    review = sentinel.review(ideas, market)
    log.info("team: %d idea(s), %d approved, %d blocked", len(ideas), len(review.approved),
             len(review.blocked))
    global last_quiet
    last_quiet = _quiet_text(market, review)
    return herald.compose(review, market, header)


def on_demand(now: dt.datetime | None = None) -> str:
    """He sent "ideas": a fresh Bybit read, grid agents only, same checks. Coins already
    sent today are shown again (he asked), but only new ones are recorded and graded."""
    from desk import grid_ideas
    market = Market(now)
    already = market.recent_grids()
    market.recent_grids = lambda: {}
    found, _ = hunt_all(market, [a for a in team() if a.kind == GRID])
    review = Sentinel(ledger=ledger.Ledger()).review(found, market)
    text, sent = herald.grid_section(review, market)
    grid_ideas.record([d for d in sent if already.get(d["coin"]) != d["state"]], "ok")
    return text or _quiet_text(market, review)


def _second_opinion():
    """The LLM desk as an extra veto inside Sentinel: OFF (config.DESK_ENABLED is off by
    default, and the desk is on demand via /desk). Kept as a hook, returns None."""
    return None


def vet_arms(rows: list[dict], now: dt.datetime | None = None) -> list[dict]:
    """Sentinel's arm stage for scan rows about to be armed (triggers/scan.py). Rows with
    no agent (other setups) pass untouched. Fails OPEN: any error keeps every row."""
    now = now or utcnow()
    try:
        s = Sentinel()
        market = Market(now, bybit_check=False)        # the scan universe is the venue list
        out = []
        for r in rows:
            agent = for_label(r.get("setup_label"))
            plan = r.get("_plan") or {}
            if agent is None or plan.get("direction") != "short":
                out.append(r)
                continue
            idea = agent.arm_idea(r["ticker"], plan.get("entry"), plan.get("stop"), now)
            rv = s.review([idea], market, stage="arm")
            if rv.approved:
                out.append(r)
            else:
                r["_status"] = "sentinel"
                r["_sentinel"] = rv.blocked[0][1]
        return out
    except Exception as exc:                      # noqa: BLE001
        log.error("team: arm stage failed, arming unchecked (%s)", exc)
        return rows


def vet_ds4(symbol: str, entry: float, stop: float, regime: str | None,
            now: dt.datetime | None = None) -> list[str]:
    """Sentinel's arm stage for one Vesper hit. [] = arm it. Fails OPEN."""
    now = now or utcnow()
    try:
        from skills.new_setups import DIST4
        agent = for_label(DIST4)
        idea = agent.arm_idea(symbol, entry, stop, now, regime=regime)
        rv = Sentinel().review([idea], Market(now, bybit_check=False), stage="arm")
        return [] if rv.approved else rv.blocked[0][1]
    except Exception as exc:                      # noqa: BLE001
        log.error("team: Vesper arm check failed, arming unchecked (%s)", exc)
        return []


__all__ = ["compose", "on_demand", "hunt_all", "vet_arms", "vet_ds4", "GRID"]
