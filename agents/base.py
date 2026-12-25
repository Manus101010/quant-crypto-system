"""
The harness every specialist agent runs in (docs/AGENTS_TEAM.md).

  Idea             one trade or grid plan, in one shape, from any agent
  SpecialistAgent  one agent, one job: hunt(market) -> ideas, self_check(idea) -> problems
  Market           the shared context for one run: candles, prices, the movers board, the
                   BTC regime and the long gate, each fetched at most once per run

Deterministic Python: no LLM calls. The same chart gives the same answer.
Signal only: nothing here places an order.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

from utils.logger import get_logger

log = get_logger("agents")

TRADE, GRID = "trade", "grid"
MIN_STOP_PCT, MAX_STOP_PCT = 1.0, 60.0          # research kept stops between 1% and 60%


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def parse_time(x) -> dt.datetime | None:
    """Naive UTC datetime from an ISO string or datetime; None if unreadable."""
    if x is None:
        return None
    try:
        t = x if isinstance(x, dt.datetime) else dt.datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        try:
            t = dt.datetime.fromisoformat(str(x)[:19])
        except (TypeError, ValueError):
            return None
    if t.tzinfo is not None:
        t = t.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return t


def finite(*xs) -> bool:
    try:
        return all(x is not None and math.isfinite(float(x)) and float(x) > 0 for x in xs)
    except (TypeError, ValueError):
        return False


@dataclass
class Idea:
    """One idea from one agent. kind "trade" (entry/stop/target or trail) or "grid"
    (range lo..hi, grids, leverage). Prices are floats in USDT."""
    agent: str
    coin: str
    side: str                                   # "short" or "long"
    kind: str                                   # TRADE or GRID
    entry: float | None
    stop: float | None
    target: float | None = None
    lo: float | None = None
    hi: float | None = None
    grids: int | None = None
    leverage: float | None = None
    trail: float | None = None
    max_hold: float | None = None
    max_hold_unit: str = "days"                 # "days" for trades, "hours" for grids
    timeframe: str = "1d"
    why: str = ""                               # one plain English line
    score: float = 0.0
    evidence: str = ""                          # the agent's research stats
    created_at: str | None = None               # when the setup formed / the signal fired
    data_as_of: str | None = None               # when the prices it uses were read
    symbol: str = ""                            # "ZEC-USD"
    ref: int | None = None                      # trigger id (trades)
    regime: str | None = None                   # BTC trend the setup formed in, if recorded
    investment: float | None = None             # grid margin
    worst_loss: float | None = None             # grid loss at the stop, USD
    liq: float | None = None                    # grid liquidation price, fully filled
    payload: dict = field(default_factory=dict)  # the original plan (trade_digest / grid_ideas)
    order: int = 0                              # the order the agent found it in
    warnings: list = field(default_factory=list)
    paper_only: bool = False

    def __post_init__(self):
        if not self.symbol:
            self.symbol = f"{self.coin}-USD"

    @property
    def short(self) -> bool:
        return self.side == "short"

    def stop_pct(self) -> float | None:
        if not finite(self.entry, self.stop):
            return None
        return abs(float(self.stop) - float(self.entry)) / float(self.entry) * 100

    def label(self) -> str:
        return f"{self.agent} · {'Short' if self.short else 'Long'} {self.coin}"


class SpecialistAgent:
    """One agent, one job. Subclasses set the class attributes and implement hunt().

    The base self_check holds the validators every agent shares; an agent adds its own
    by overriding extra_checks()."""
    name: str = ""
    job: str = ""
    kind: str = TRADE
    side: str = "short"
    timeframes: tuple = ("1d",)
    regimes: frozenset | None = None            # BTC daily trends it may trade in; None = any
    needs_long_gate: bool = False
    setup_label: str | None = None              # the research setup it wraps (trades)
    research: str = ""                          # where the rules and stats come from
    stats: str = ""                             # the headline research numbers
    min_stop_pct: float = MIN_STOP_PCT
    max_stop_pct: float = MAX_STOP_PCT
    max_data_age: dt.timedelta = dt.timedelta(hours=2)    # prices older than this are stale
    max_signal_age: dt.timedelta = dt.timedelta(hours=30)  # setups older than this are stale

    def hunt(self, market: "Market") -> list[Idea]:
        raise NotImplementedError

    def self_check(self, idea: Idea, market: "Market | None" = None) -> list[str]:
        """This agent's own validators. [] = fine; otherwise plain English problems."""
        out = []
        if idea.side != self.side:
            out.append(f"{self.name} only finds {self.side}s, got a {idea.side}")
        if not finite(idea.entry, idea.stop):
            out.append("entry or stop missing")
            return out
        if idea.short and idea.stop <= idea.entry:
            out.append("stop is not above the entry for a short")
        if not idea.short and idea.stop >= idea.entry:
            out.append("stop is not below the entry for a long")
        sp = idea.stop_pct()
        if sp is not None and not (self.min_stop_pct <= sp <= self.max_stop_pct):
            out.append(f"stop {sp:.1f}% away, outside {self.min_stop_pct:g}% to {self.max_stop_pct:g}%")
        now = market.now if market else utcnow()
        asof = parse_time(idea.data_as_of)
        if asof is None:
            out.append("no data time")
        elif now - asof > self.max_data_age:
            out.append(f"prices {(now - asof).total_seconds() / 3600:.1f}h old, older than its "
                       f"{self.max_data_age.total_seconds() / 3600:g}h limit")
        made = parse_time(idea.created_at)
        if made is not None and now - made > self.max_signal_age:
            out.append(f"setup {(now - made).total_seconds() / 3600:.0f}h old, older than its "
                       f"{self.max_signal_age.total_seconds() / 3600:g}h limit")
        if market is not None:
            coins = market.bybit_coins()
            if coins is not None and idea.coin not in coins:
                out.append(f"{idea.coin} is not on the Bybit perp list")
        out += self.extra_checks(idea)
        return out

    def extra_checks(self, idea: Idea) -> list[str]:
        return []

    def describe(self) -> dict:
        return {"name": self.name, "job": self.job, "kind": self.kind, "side": self.side,
                "timeframes": list(self.timeframes),
                "regimes": sorted(self.regimes) if self.regimes else "any",
                "needs_long_gate": self.needs_long_gate, "setup": self.setup_label,
                "research": self.research, "stats": self.stats,
                "stop_band_pct": (self.min_stop_pct, self.max_stop_pct)}


def _live_coins() -> set[str]:
    """Coins he has open on Bybit right now, as Overwatch sees them. Empty if unknown."""
    try:
        from utils.bybit_eye import live_coins
        return {f"{c}-USD" for c in live_coins()}
    except Exception as exc:                      # noqa: BLE001
        log.warning("market: live Bybit coins unavailable (%s)", exc)
        return set()


class Market:
    """Shared context for one run. Everything is fetched lazily and at most once, so six
    agents cost no more exchange calls than the old single pipeline. Overrides exist for
    tests and dry runs (prices, board, longs_ok, btc_trend)."""

    def __init__(self, now: dt.datetime | None = None, *, prices: dict | None = None,
                 board: dict | None = None, longs_ok: bool | None = None,
                 btc_trend: str | None = None, bybit: set | None = None, fetch=None,
                 bybit_check: bool = True):
        self.now = parse_time(now) if now else utcnow()
        self._prices = prices
        self._board = board
        self._board_note = ""
        self._longs_ok = longs_ok
        self._btc = btc_trend
        self._bybit = bybit
        self._bybit_loaded = bybit is not None or not bybit_check
        self._fetch = fetch
        self._candles: dict = {}
        self._price: dict = {}
        self._price_at: dict = {}
        self._pending = None
        self._book = None
        self._book_loaded = False
        self.trade_skips: list[tuple] = []      # (trigger id, coin, agent): no plan worth placing
        self.grid_skips: list[tuple] = []       # (coin, why): sizing failed
        self.unpriced: list[tuple] = []         # (trigger id, coin, agent): no live price, retried

    # ── candles and prices ────────────────────────────────────────────────────
    def candles(self, symbol: str, timeframe: str, limit: int):
        """Candles for one coin, fetched once per (coin, timeframe) per run."""
        key = (symbol, timeframe)
        hit = self._candles.get(key)
        if hit is not None and hit[0] >= limit:
            return hit[1]
        if self._fetch is not None:
            df = self._fetch(symbol, timeframe, limit)
        else:
            from config import CANDLE_VENUE
            from utils.exchange import get_ohlcv
            df = get_ohlcv(symbol, timeframe, limit, exchange=CANDLE_VENUE)
        self._candles[key] = (limit, df)
        return df

    def price(self, symbol: str) -> float | None:
        """Live price (last 1h close, as trade_digest._live_price), once per coin per run."""
        if symbol in self._price:
            return self._price[symbol]
        px = None
        if self._prices is not None:
            px = self._prices.get(symbol)
        else:
            try:
                df = self.candles(symbol, "1h", 3)
                px = float(df["close"].iloc[-1]) if df is not None and len(df) else None
            except Exception as exc:              # noqa: BLE001
                log.warning("market: no price for %s (%s)", symbol, exc)
        self._price[symbol] = px
        self._price_at[symbol] = utcnow() if self._prices is None else self.now
        return px

    def price_time(self, symbol: str) -> str:
        return (self._price_at.get(symbol) or self.now).isoformat(timespec="seconds")

    # ── shared boards and gates ───────────────────────────────────────────────
    def board(self) -> dict:
        """The movers board (desk/movers via grid_ideas.load_board). Raises on failure:
        the grid agents are isolated by the team, the trade agents never need it."""
        if self._board is None:
            from desk import grid_ideas
            self._board, self._board_note = grid_ideas.load_board(self.now)
        return self._board

    @property
    def board_note(self) -> str:
        return self._board_note

    @property
    def long_gate(self) -> bool:
        """Longs allowed (utils.breadth.long_gate). Fails CLOSED: unknown means no longs."""
        if self._longs_ok is None:
            from desk import grid_ideas
            self._longs_ok = bool(grid_ideas._longs_ok())
        return self._longs_ok

    @property
    def grid_long_gate(self) -> bool:
        """Long GRIDS allowed: the full long gate, or BTC's 4h trending up (a bounce).
        Fails closed. In a bounce (full gate shut) long grids are capped at 3x."""
        if getattr(self, "_grid_longs", None) is None:
            if self.long_gate:
                self._grid_longs = True
            else:
                from desk import grid_ideas
                self._grid_longs = bool(grid_ideas._btc4_up())
        return self._grid_longs

    @property
    def btc_trend(self) -> str:
        """BTC daily trend now (UP / MIXED / DOWN, "NA" if unknown). Informational."""
        if self._btc is None:
            try:
                from utils.btc_regime import btc_daily_close
                from skills.new_setups import btc_trend
                c = btc_daily_close()
                self._btc = str(btc_trend(c).iloc[-1]) if c is not None and len(c) else "NA"
            except Exception as exc:              # noqa: BLE001
                log.warning("market: BTC trend unavailable (%s)", exc)
                self._btc = "NA"
        return self._btc

    def bybit_coins(self) -> set | None:
        if not self._bybit_loaded:
            from desk import grid_ideas
            self._bybit = grid_ideas.bybit_universe()
            self._bybit_loaded = True
        return self._bybit

    # ── the book ──────────────────────────────────────────────────────────────
    def pending_trades(self) -> list[dict]:
        """Fired research shorts waiting for a trade message (trade_digest.pending)."""
        if self._pending is None:
            import trade_digest
            self._pending = trade_digest.pending(self.now)
        return self._pending

    def book(self) -> dict | None:
        """{"open": [fired trades still open, this tracking period or taken],
            "armed": [active triggers], "n_taken": open trades you took}, or None if the
        database could not be read (Sentinel then skips the book rules and says so)."""
        if not self._book_loaded:
            self._book_loaded = True
            try:
                from triggers import db as tdb
                from triggers.outcomes import track_from, _in_period, is_basket_capped
                start = track_from()
                open_all = [t for t in tdb.get_fired_trades(open_only=True)
                            if t.get("taken") or _in_period(t, start)]
                self._book = {"open": open_all, "armed": tdb.get_triggers("active"),
                              "live": _live_coins(),
                              "n_taken": sum(1 for t in open_all
                                             if t.get("taken") and not is_basket_capped(t))}
            except Exception as exc:              # noqa: BLE001
                log.warning("market: open book unavailable (%s)", exc)
                self._book = None
        return self._book

    def recent_grids(self) -> dict:
        """{coin: state} of grid ideas sent in the last 24h (grid_ideas dedupe)."""
        from desk import grid_ideas
        return grid_ideas._recent(grid_ideas.load_index(), self.now)
