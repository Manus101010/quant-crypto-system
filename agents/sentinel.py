"""
Sentinel, the checker. Every idea from every specialist passes through here before
Herald writes a word. It returns approved ideas and blocked ideas, each block with plain
English reasons, and logs and stores every block (app_state sentinel:<date>) for audit.

Rules (docs/AGENTS_TEAM.md has the same list):
  R1  switched off       the agent (or its setup) was switched off by hand
  R2  self check         the agent's own validators (stop side, stop band, fresh data,
                         coin on the Bybit list, its own rule checks)
  R3  schema             every field the message needs is there
  R4  trade risk         a trade sized by planned_position loses at most 25% of the margin
                         at the stop (slip and fees included) and its liquidation sits
                         beyond the stop. (The old "entry vs live price" check was removed:
                         the entry IS the live price, and a move past the plan's validity
                         is already a skip in trade_digest.plan_for.)
  R5  stop               on the correct side, between 1% and 60% from the entry
  R6  grid risk          stop beyond the range edge, liquidation beyond the stop at the
                         stated leverage, worst case at the stop <= 25% of the margin,
                         leverage 3x to 5x, margin no more than the position margin
  R7  regime             the BTC trend the setup formed in is one the agent may trade;
                         Tailwind only with the long gate open
  R8  stale              prices and setup no older than the agent's limits
  R9  basket cap         a signal fired over the daily basket cap is paper only
  R10 already in         a coin with an open trade (or, for grids, an armed trigger)
  R11 one per coin       one idea per coin per run, priority Dusk > Vesper > Ricochet >
                         Undertow > Tipover > Tailwind
  R12 repeat grid        same coin, same state already sent in the last 24h
  R13 caps               trades per Sydney fire day and direction <= FIRE_CAP_PER_DIR_PER_DAY,
                         Vesper <= DS4_MAX_SHORTS_PER_DAY a day, grids <= 3 per message (best score),
                         open trades you took + new trades <= MAX_OPEN_POSITIONS
  R14 track record       an agent whose last 20 graded ideas average below -0.2R gets a
                         warning line and is marked PAPER ONLY. Never switched off here:
                         switching off stays manual (config.DECAY_WATCH_MANUAL_ONLY).

An optional second opinion (the LLM desk, config.DESK_ENABLED) can be passed in; it is
off by default, may only block, and its failure never blocks anything.

Transient vs permanent: a block for a reason that can clear by the next slot (the open
positions cap, stale or missing data, a failed check) is TRANSIENT: the trade stays
pending and is offered again at the next slot until trade_digest.MAX_AGE_H. Every other
block is PERMANENT and the trade is marked skipped (it never goes out later).

Deterministic: same ideas and same book give the same verdicts.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass, field

from agents.base import GRID, MAX_STOP_PCT, MIN_STOP_PCT, TRADE, Idea, Market, finite, log
from agents.specialists import PRIORITY, by_name

TRANSIENT_MARKERS = ("check failed", "open positions", "prices ", "data ", "no data time",
                     "unavailable")
MAX_GRID_IDEAS = 3            # desk/grid_ideas.MAX_IDEAS
GRID_LEV_MIN, GRID_LEV_MAX = 3, 5
PAPER_AVG_R = -0.2            # last-20 average below this: paper only (R14)
PAPER_LAST_N = 20
PAPER_MIN_N = 10              # need at least this many graded ideas before judging
AUDIT_KEEP = 200              # blocked entries kept per day in sentinel:<date>
OFF_KEY = "agents:off"        # app_state: JSON list of agent names switched off by hand


def is_transient(reasons: list[str]) -> bool:
    """True when EVERY reason can clear by the next slot (see the module doc)."""
    return bool(reasons) and all(any(m in r for m in TRANSIENT_MARKERS) for r in reasons)


@dataclass
class Review:
    approved: list = field(default_factory=list)
    blocked: list = field(default_factory=list)          # [(Idea, [reasons])]
    notes: list = field(default_factory=list)            # rule-level notes (book unavailable...)

    def transient(self, idea: Idea) -> bool:
        return is_transient(self.reasons_for(idea))

    def reasons_for(self, idea: Idea) -> list[str]:
        for i, rs in self.blocked:
            if i is idea:
                return rs
        return []


def _cfg(name, default):
    try:
        import config
        return getattr(config, name, default)
    except Exception:                                     # noqa: BLE001
        return default


def switched_off() -> set:
    """Agents switched off by hand: config AGENTS_OFF plus app_state agents:off."""
    out = set(_cfg("AGENTS_OFF", set()) or set())
    try:
        from triggers import db as tdb
        raw = tdb.get_state(OFF_KEY)
        if raw:
            out |= {str(x) for x in json.loads(raw)}
    except Exception as exc:                              # noqa: BLE001
        log.warning("sentinel: agents:off unreadable (%s)", exc)
    return out


def _deactivated_setups() -> set | None:
    try:
        from triggers.scan import effective_deactivated
        return effective_deactivated() | set(_cfg("RETIRED_SETUPS", set()))
    except Exception as exc:                              # noqa: BLE001
        log.warning("sentinel: deactivations unreadable (%s)", exc)
        return None


def _fire_day(idea: Idea) -> str:
    """Sydney day the signal fired (the basket cap's day), "?" if unknown."""
    from agents.base import parse_time
    t = parse_time(idea.created_at)
    if t is None:
        return "?"
    try:
        from guard.ledger import sydney_day
        return sydney_day(t)
    except Exception:                                     # noqa: BLE001
        return t.strftime("%Y-%m-%d")


class Sentinel:
    def __init__(self, *, ledger=None, second_opinion=None, store: bool = True):
        self.agents = by_name()
        self.ledger = ledger
        self.second_opinion = second_opinion
        self.store = store

    # ── per idea rules ────────────────────────────────────────────────────────
    def schema(self, idea: Idea) -> list[str]:
        need = ["agent", "coin", "side", "kind", "entry", "stop", "timeframe", "why",
                "created_at", "data_as_of", "max_hold"]
        if idea.kind == TRADE:
            need += ["target"] if not idea.trail else ["trail"]
        elif idea.kind == GRID:
            need += ["lo", "hi", "grids", "leverage", "investment", "worst_loss"]
        else:
            return [f"unknown kind {idea.kind!r}"]
        miss = [k for k in need if getattr(idea, k) in (None, "")]
        return [f"missing {', '.join(miss)}"] if miss else []

    def numbers(self, idea: Idea) -> list[str]:
        nums = {"entry": idea.entry, "stop": idea.stop}
        if idea.kind == GRID:
            nums.update(lo=idea.lo, hi=idea.hi)
        bad = [k for k, v in nums.items() if not finite(v)]
        if bad:
            return [f"{', '.join(bad)} not a positive number"]
        if idea.target is not None and not finite(idea.target):
            return ["target not a positive number"]
        return []

    def trade_risk(self, idea: Idea) -> list[str]:
        """R4: the planned position at the stop loses <= MAX_LOSS_PCT_OF_MARGIN of the margin
        (with slip and fees) and liquidation sits beyond the stop."""
        if idea.kind != TRADE or not finite(idea.entry, idea.stop):
            return []
        from guard.preflight import DEFAULT_MMR, liq_price
        from triggers.outcomes import planned_position
        pos = planned_position(idea.entry, idea.stop)
        if not pos:
            return ["no position size for this stop"]
        margin = float(_cfg("POSITION_MARGIN_USD", 150.0))
        cap = margin * float(_cfg("MAX_LOSS_PCT_OF_MARGIN", 25.0)) / 100
        out = []
        if pos["worst_loss"] > cap + 1e-6:
            out.append(f"worst case at the stop ${pos['worst_loss']:.2f} above ${cap:.2f}")
        liq = liq_price(idea.side, pos["notional"] / idea.entry, idea.entry, pos["margin"], DEFAULT_MMR)
        if math.isfinite(liq) and ((idea.short and liq <= idea.stop) or (not idea.short and liq >= idea.stop)):
            out.append(f"liquidation {liq:g} before the stop {idea.stop:g} at {pos['leverage']}x")
        return out

    def stop_rules(self, idea: Idea) -> list[str]:
        if not finite(idea.entry, idea.stop):
            return []
        out = []
        if idea.short and idea.stop <= idea.entry:
            out.append("stop below the entry on a short")
        if not idea.short and idea.stop >= idea.entry:
            out.append("stop above the entry on a long")
        sp = idea.stop_pct()
        if sp is not None and not (MIN_STOP_PCT <= sp <= MAX_STOP_PCT):
            out.append(f"stop {sp:.2f}% away, outside {MIN_STOP_PCT:g}% to {MAX_STOP_PCT:g}%")
        if idea.target is not None and finite(idea.target) and idea.kind == TRADE:
            if idea.short and idea.target >= idea.entry:
                out.append("take profit above the entry on a short")
            if not idea.short and idea.target <= idea.entry:
                out.append("take profit below the entry on a long")
        return out

    def grid_risk(self, idea: Idea) -> list[str]:
        if idea.kind != GRID:
            return []
        out = []
        margin = float(_cfg("POSITION_MARGIN_USD", 150.0))
        pct = float(_cfg("MAX_LOSS_PCT_OF_MARGIN", 25.0))
        inv = float(idea.investment or 0)
        if inv > margin + 1e-9:
            out.append(f"investment ${inv:,.0f} above the ${margin:,.0f} position margin")
        if not (idea.leverage and GRID_LEV_MIN <= float(idea.leverage) <= GRID_LEV_MAX):
            out.append(f"leverage {idea.leverage}x outside {GRID_LEV_MIN}x to {GRID_LEV_MAX}x")
        if finite(idea.lo, idea.hi, idea.stop):
            if idea.short and idea.stop <= idea.hi:
                out.append("grid stop inside the range (Bybit rejects it)")
            if not idea.short and idea.stop >= idea.lo:
                out.append("grid stop inside the range (Bybit rejects it)")
        cap = inv * pct / 100
        if idea.worst_loss is None or not math.isfinite(float(idea.worst_loss)):
            out.append("worst case at the stop unknown")
        elif float(idea.worst_loss) > cap + 1e-6:
            out.append(f"worst case ${float(idea.worst_loss):.2f} above {pct:g}% of the margin (${cap:.2f})")
        liq = idea.liq
        if liq is not None and math.isfinite(float(liq)) and finite(idea.stop):
            if idea.short and float(liq) <= idea.stop:
                out.append(f"liquidation {float(liq):g} before the stop {idea.stop:g}")
            if not idea.short and float(liq) >= idea.stop:
                out.append(f"liquidation {float(liq):g} before the stop {idea.stop:g}")
        return out

    def regime(self, idea: Idea, agent, market: Market) -> list[str]:
        if agent is None:
            return []
        if agent.regimes and idea.regime and idea.regime not in agent.regimes:
            return [f"formed with BTC {idea.regime}; {agent.name} only trades in "
                    f"{'/'.join(sorted(agent.regimes))}"]
        if agent.needs_long_gate and not (market and market.grid_long_gate):
            return ["long gate shut"]
        if (agent.needs_long_gate and idea.side == "long" and market and not market.long_gate
                and (idea.leverage or 0) > 3):
            return ["bounce long grid above 3x"]
        return []

    def stale(self, idea: Idea, agent, market: Market) -> list[str]:
        from agents.base import parse_time
        now = market.now if market else dt.datetime.utcnow()
        asof = parse_time(idea.data_as_of)
        lim = agent.max_data_age if agent else dt.timedelta(hours=2)
        if asof is None:
            return ["no data time"]
        if now - asof > lim:
            return [f"data {(now - asof).total_seconds() / 60:.0f} min old"]
        return []

    def basket(self, idea: Idea) -> list[str]:
        row = (idea.payload or {}).get("row")
        if row is not None:
            from triggers.outcomes import is_basket_capped
            if is_basket_capped(row):
                return ["fired over the daily basket cap (paper only)"]
        return []

    def already_in(self, idea: Idea, book: dict | None, run_refs: set) -> list[str]:
        if book is None:
            return []
        if idea.kind == GRID:                 # paper signals he never took don't block a grid
            mine = {t["symbol"] for t in book["open"] if t.get("taken")} | set(book.get("live") or ())
            return [f"you already have {idea.coin} open"] if idea.symbol in mine else []
        open_coins = {t["symbol"] for t in book["open"] if t.get("id") not in run_refs}
        if idea.symbol in open_coins:
            return [f"{idea.coin} already has an open trade"]
        return []

    def track_record(self, idea: Idea, cards: dict) -> None:
        c = cards.get(idea.agent) or {}
        last = c.get("last20") or []
        if len(last) >= PAPER_MIN_N:
            avg = sum(last) / len(last)
            if avg < PAPER_AVG_R:
                idea.paper_only = True
                idea.warnings.append(f"⚠️ Paper only: {idea.agent}'s last {len(last)} graded ideas "
                                     f"average {avg:+.2f}R. Switching it off stays your call.")

    # ── the review ────────────────────────────────────────────────────────────
    def check_one(self, idea: Idea, market: Market | None, *, stage: str = "message",
                  off: set | None = None, deact: set | None = None) -> list[str]:
        """Per idea rules R1 to R9. Arm stage runs R1 to R7 only (the scan has its own
        book, drift and cap filters)."""
        agent = self.agents.get(idea.agent)
        reasons = []
        if agent is None:
            return [f"unknown agent {idea.agent!r}"]
        if off and idea.agent in off:
            reasons.append(f"{idea.agent} is switched off")
        if deact and agent.setup_label in deact:
            reasons.append(f"{agent.setup_label} is switched off")
        reasons += [f"self check: {r}" for r in agent.self_check(idea, market)]
        reasons += self.schema(idea) if stage == "message" else []
        reasons += self.numbers(idea)
        reasons += self.trade_risk(idea)
        reasons += self.stop_rules(idea)
        reasons += self.grid_risk(idea)
        reasons += self.regime(idea, agent, market)
        if stage == "message":
            reasons += self.stale(idea, agent, market)
            reasons += self.basket(idea)
        seen, out = set(), []
        for r in reasons:                                 # same reason twice reads badly
            if r not in seen:
                seen.add(r)
                out.append(r)
        return out

    def review(self, ideas: list[Idea], market: Market, *, stage: str = "message") -> Review:
        rv = Review()
        off = switched_off()
        deact = _deactivated_setups()
        if deact is None:
            rv.notes.append("setup switch offs could not be read")
        book = market.book() if stage == "message" else None
        if stage == "message" and book is None:
            rv.notes.append("open trades could not be read: R10 and the open positions cap skipped")
        run_refs = {i.ref for i in ideas if i.ref is not None} | {s[0] for s in market.trade_skips}
        cards = {}
        if stage == "message" and self.ledger is not None:
            try:
                cards = self.ledger.scorecards(market.now)
            except Exception as exc:                      # noqa: BLE001
                log.warning("sentinel: scorecards unavailable (%s)", exc)
                rv.notes.append("track records could not be read")

        survivors = []
        for idea in ideas:
            try:
                rs = self.check_one(idea, market, stage=stage, off=off, deact=deact)
                if stage == "message":
                    rs += self.already_in(idea, book, run_refs)
            except Exception as exc:                      # noqa: BLE001
                rs = [f"check failed ({type(exc).__name__})"]   # fail closed per idea
            if rs:
                rv.blocked.append((idea, rs))
            else:
                survivors.append(idea)
        if stage != "message":
            rv.approved = survivors
            self._audit(rv, market, stage)
            return rv

        # R11 one idea per coin, by agent priority then the agent's own order
        rank = {n: k for k, n in enumerate(PRIORITY)}
        survivors.sort(key=lambda i: (rank.get(i.agent, 99), i.order))
        winners, by_coin = [], {}
        for idea in survivors:
            if idea.coin in by_coin:
                rv.blocked.append((idea, [f"one idea per coin: {by_coin[idea.coin]} has {idea.coin}"]))
                continue
            by_coin[idea.coin] = idea.agent
            winners.append(idea)

        # R12 repeat grid (same coin, same state in 24h)
        try:
            recent = market.recent_grids() if any(i.kind == GRID for i in winners) else {}
        except Exception as exc:                          # noqa: BLE001
            log.warning("sentinel: recent grid ideas unreadable (%s)", exc)
            recent = {}
        kept = []
        for idea in winners:
            if idea.kind == GRID and recent.get(idea.coin) == (idea.payload or {}).get("state"):
                rv.blocked.append((idea, [f"{idea.coin} {idea.payload.get('state')} already sent in the last 24h"]))
            else:
                kept.append(idea)

        # R13 caps
        approved = []
        per_dir = int(_cfg("FIRE_CAP_PER_DIR_PER_DAY", 3) or 0)
        ds4_cap = _cfg("DS4_MAX_SHORTS_PER_DAY", None)
        max_open = int(_cfg("MAX_OPEN_POSITIONS", 10))
        n_taken = (book or {}).get("n_taken", 0)
        dirs, n_vesper, n_trades = {}, {}, 0
        for idea in [i for i in kept if i.kind == TRADE]:
            day = _fire_day(idea)
            why = None
            if per_dir and dirs.get((day, idea.side), 0) >= per_dir:
                why = f"cap: {per_dir} {idea.side}s already for the {day} Sydney day"
            elif idea.agent == "Vesper" and ds4_cap is not None and n_vesper.get(day, 0) >= ds4_cap:
                why = f"cap: Vesper may use at most {ds4_cap} of the daily short slots"
            elif book is not None and n_taken + n_trades >= max_open:
                why = f"cap: {max_open} open positions"
            if why:
                rv.blocked.append((idea, [why]))
                continue
            dirs[(day, idea.side)] = dirs.get((day, idea.side), 0) + 1
            n_vesper[day] = n_vesper.get(day, 0) + (idea.agent == "Vesper")
            n_trades += 1
            approved.append(idea)
        grids = sorted([i for i in kept if i.kind == GRID], key=lambda i: -i.score)
        for k, idea in enumerate(grids):
            if k >= MAX_GRID_IDEAS:
                rv.blocked.append((idea, [f"cap: {MAX_GRID_IDEAS} grid ideas per message"]))
            else:
                approved.append(idea)

        # R14 track record (warn, paper only; never blocks, never switches off)
        for idea in approved:
            self.track_record(idea, cards)

        if self.second_opinion is not None:
            final = []
            for idea in approved:
                try:
                    veto = self.second_opinion(idea)
                except Exception as exc:                  # noqa: BLE001
                    log.warning("sentinel: second opinion failed for %s (%s)", idea.coin, exc)
                    veto = None
                if veto:
                    rv.blocked.append((idea, [f"second opinion: {veto}"]))
                else:
                    final.append(idea)
            approved = final
        rv.approved = approved
        self._audit(rv, market, stage)
        return rv

    # ── audit ─────────────────────────────────────────────────────────────────
    def _audit(self, rv: Review, market: Market | None, stage: str) -> None:
        now = market.now if market else dt.datetime.utcnow()
        for idea, rs in rv.blocked:
            log.info("sentinel %s: BLOCKED %s (%s): %s", stage, idea.label(), idea.kind, "; ".join(rs))
        for idea in rv.approved:
            log.info("sentinel %s: approved %s%s", stage, idea.label(),
                     " (paper only)" if idea.paper_only else "")
        if not self.store or (stage != "message" and not rv.blocked):
            return
        try:
            from triggers import db as tdb
            key = f"sentinel:{now:%Y-%m-%d}"
            try:
                cur = json.loads(tdb.get_state(key) or "{}")
                if not isinstance(cur, dict):
                    cur = {}
            except (TypeError, ValueError):
                cur = {}
            cur["runs"] = int(cur.get("runs", 0)) + 1
            cur["approved"] = int(cur.get("approved", 0)) + len(rv.approved)
            cur["blocked_n"] = int(cur.get("blocked_n", 0)) + len(rv.blocked)
            log_ = list(cur.get("blocked") or [])
            log_ += [{"t": now.isoformat(timespec="minutes"), "stage": stage, "agent": i.agent,
                      "coin": i.coin, "kind": i.kind, "ref": i.ref, "reasons": rs}
                     for i, rs in rv.blocked]
            cur["blocked"] = log_[-AUDIT_KEEP:]
            if rv.notes:
                cur["notes"] = sorted(set(cur.get("notes") or []) | set(rv.notes))
            tdb.set_state(key, json.dumps(cur))
        except Exception as exc:                          # noqa: BLE001
            log.warning("sentinel: audit not stored (%s)", exc)
