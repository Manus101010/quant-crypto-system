"""
Herald, the message writer. Writes the trade and grid sections from Sentinel's approved
ideas only, reusing the existing text (trade_digest.card / wrap, grid_ideas.render), with
each idea headed by the agent that found it, e.g. "Dusk · Short ZEC".

Returns the trade text, the plan/skip records trade_digest.deliver needs (so each trade
still goes out at most once, PR #19), the grid text and the grid ideas to record after
the send (grid_ideas.record, PR #21).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from agents.base import GRID, TRADE, Market, log


@dataclass
class Composition:
    trades: str = ""
    recs: list = field(default_factory=list)
    grid: str = ""
    grid_ideas: list = field(default_factory=list)

    def __iter__(self):                       # (trades, recs, grid, grid_ideas)
        return iter((self.trades, self.recs, self.grid, self.grid_ideas))


def _notes(idea) -> tuple:
    return tuple(idea.warnings)


def _first_time_held(ref) -> bool:
    """True the first time a trade is held back for a transient reason. Best effort."""
    try:
        from triggers import db as tdb
        key = f"held_shown:{ref}"
        if tdb.get_state(key):
            return False
        tdb.set_state(key, "1")
    except Exception as exc:                  # noqa: BLE001
        log.warning("herald: held line memory unavailable (%s)", exc)
    return True


def trade_section(review, market: Market, header: str = "Today's trades") -> tuple[str, list]:
    import trade_digest as td
    try:
        from triggers.outcomes import planned_position
    except Exception:                         # noqa: BLE001
        planned_position = None
    recs, cards = [], []
    approved = sorted([i for i in review.approved if i.kind == TRADE], key=lambda i: i.order)
    for idea in approved:
        row, plan = idea.payload["row"], idea.payload["plan"]
        cards.append(td.card(row, plan, planned_position,
                             title=f"{idea.agent} · Short {idea.coin}", notes=_notes(idea)))
        recs.append(("plan", idea.ref, td.plan_payload(plan, market.now)))
    skipped = []
    for tid, coin, _agent in market.trade_skips:
        skipped.append(coin)
        recs.append(("skip", tid, None))
    held = []
    from agents.sentinel import is_transient
    for idea, reasons in review.blocked:
        if idea.kind != TRADE or idea.ref is None:
            continue
        if is_transient(reasons):
            # stays pending (no record): offered again next slot until MAX_AGE_H.
            # The held line is shown once per trade, not every slot.
            if _first_time_held(idea.ref):
                held.append(f"{idea.agent} · {idea.coin} ({reasons[0]}; will retry)")
            continue
        held.append(f"{idea.agent} · {idea.coin} ({reasons[0]})")
        recs.append(("skip", idea.ref, None))
    return td.wrap(cards, skipped, header, held), recs


def grid_section(review, market: Market) -> tuple[str, list]:
    from desk import grid_ideas
    ideas = []
    for idea in sorted([i for i in review.approved if i.kind == GRID], key=lambda i: -i.score):
        d = dict(idea.payload)
        d["agent"] = idea.agent
        if idea.warnings:
            d["_notes"] = list(idea.warnings)
        ideas.append(d)
    if not ideas:
        return "", []
    try:
        board = market.board()
        _, watch, skips = grid_ideas.classify(board, longs_ok=market.grid_long_gate)
    except Exception as exc:                  # noqa: BLE001
        log.warning("herald: watch and skip lines unavailable (%s)", exc)
        watch, skips = [], []
    skips = list(skips) + list(market.grid_skips)
    watch.sort(key=lambda r: -(r.get("pct") or 0))
    sel = {"ideas": ideas, "watch": watch[:grid_ideas.MAX_WATCH], "skips": skips}
    return grid_ideas.finalize(sel, market.now, market.board_note)


def compose(review, market: Market, header: str = "Today's trades") -> Composition:
    """Both sections. The grid section is isolated: its failure never stops the trades."""
    trades, recs = trade_section(review, market, header)
    try:
        grid, gideas = grid_section(review, market)
    except Exception as exc:                  # noqa: BLE001
        log.error("herald: grid section failed, sending without it (%s)", exc)
        grid, gideas = "", []
    return Composition(trades, recs, grid, gideas)
