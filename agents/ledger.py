"""
Ledger, the grader. Every idea gets a grade and every agent a scorecard.

  trades  graded by the existing tracker (triggers/outcomes.update_open_trades, run by the
          monitor) on the plan the message sent (trade_digest.with_plan). Ledger reads the
          closed rows: r_multiple, by setup -> agent. Skipped and basket capped signals
          were never ideas and are left out.
  grids   graded by desk/grid_ideas.grade_due (1h candles after the max hold); Ledger
          reads pnl_r from the grid_ideas index, by state -> agent.

Scorecard per agent: n, win rate, average R, the last 20 R. Results are R and rates only,
never account dollars. The morning brief gets one line per agent for the last 7 days.
"""
from __future__ import annotations

import datetime as dt

from agents.base import log, parse_time, utcnow
from agents.specialists import PRIORITY, team

LAST_N = 20


def _label_map() -> dict:
    return {a.setup_label: a.name for a in team() if a.setup_label}


def grade(now: dt.datetime | None = None) -> int:
    """Grade what is due (grids; trades are advanced by the monitor). Never raises."""
    try:
        from desk import grid_ideas
        return grid_ideas.grade_due(now=now or utcnow())
    except Exception as exc:                  # noqa: BLE001
        log.warning("ledger: grid grading failed (%s)", exc)
        return 0


def trade_records() -> list[tuple]:
    """[(agent, time, R)] for closed trades of the team's setups, this tracking period."""
    from triggers import db as tdb
    from triggers.outcomes import _in_period, is_basket_capped, track_from
    lm = _label_map()
    start = track_from()
    out = []
    for t in tdb.get_fired_trades():
        agent = lm.get(t.get("setup_label"))
        if (not agent or not t.get("outcome") or t.get("outcome") == "skipped"
                or t.get("r_multiple") is None or is_basket_capped(t) or not _in_period(t, start)):
            continue
        when = parse_time(t.get("exit_at")) or parse_time(t.get("fired_at"))
        out.append((agent, when, float(t["r_multiple"])))
    return out


def grid_records() -> list[tuple]:
    """[(agent, time sent, R)] for graded grid ideas (grid estimate pnl_r)."""
    from desk import grid_ideas
    out = []
    for e in grid_ideas.load_index() or []:
        g = e.get("grade") or {}
        if g.get("no_data") or g.get("pnl_r") is None:
            continue
        agent = e.get("agent") or grid_ideas.AGENT_BY_STATE.get(e.get("state"))
        if agent:
            out.append((agent, parse_time(e.get("t")), float(g["pnl_r"])))
    return out


def records() -> list[tuple]:
    out = []
    for f in (trade_records, grid_records):
        try:
            out += f()
        except Exception as exc:              # noqa: BLE001
            log.warning("ledger: %s unavailable (%s)", f.__name__, exc)
    return out


def card(rs: list[float]) -> dict:
    if not rs:
        return {"n": 0, "win_rate": None, "avg_r": None, "last20": [], "last20_avg": None}
    last = rs[-LAST_N:]
    return {"n": len(rs), "win_rate": sum(r > 0 for r in rs) / len(rs), "avg_r": sum(rs) / len(rs),
            "last20": last, "last20_avg": sum(last) / len(last)}


def scorecards(now: dt.datetime | None = None, recs: list | None = None) -> dict:
    """{agent: scorecard} over every graded idea, oldest first (last20 = most recent)."""
    recs = records() if recs is None else recs
    by = {n: [] for n in PRIORITY}
    for agent, when, r in sorted(recs, key=lambda x: x[1] or dt.datetime.min):
        by.setdefault(agent, []).append(r)
    return {a: card(rs) for a, rs in by.items()}


def weekly_lines(now: dt.datetime | None = None, recs: list | None = None) -> str:
    """One line per agent with ideas graded in the last 7 days. R and win rate only."""
    now = now or utcnow()
    recs = records() if recs is None else recs
    week = [(a, w, r) for a, w, r in recs if w is not None and now - w <= dt.timedelta(days=7)]
    if not week:
        return ""
    lines = ["<b>Team last 7 days</b> (graded ideas, R and win rate)"]
    for name in PRIORITY:
        rs = [r for a, _, r in week if a == name]
        if not rs:
            continue
        c = card(rs)
        lines.append(f"{name}: {c['n']} graded, win rate {c['win_rate'] * 100:.0f}%, "
                     f"average {c['avg_r']:+.2f}R")
    return "\n".join(lines) if len(lines) > 1 else ""


class Ledger:
    """Object form for Sentinel (track record rule) and the team."""

    def grade(self, now=None) -> int:
        return grade(now)

    def scorecards(self, now=None) -> dict:
        return scorecards(now)

    def weekly_lines(self, now=None) -> str:
        return weekly_lines(now)
