"""
Distribution Short 4h (DS4) live scan, run just after each 4h candle close
(00:05, 04:05, ... 20:05 UTC) by triggers/autoscan.run_due.

Research: research/always_on/run.py (pre-registered 23 Dec 2026). The exact
Distribution Short rules on COMPLETE 4h candles, short, stop 3.5 x 4h ATR, trail
3.5 x 4h ATR, take profit 2R, up to 10 days, ONLY while BTC's daily trend is UP
(it lost in MIXED and DOWN). BTC UP out of sample n 616, PF 1.34 vs random 1.00,
t 2.87; in sample PF 1.81.

A hit is armed as an "enter_now_short" trigger exactly like a daily DS, so the
monitor's next poll fires it quietly (basket cap, drift checks, stop re-anchored at
the fire price) and the next trade message (7am brief, 3:30pm, 7pm Sydney) sends
it. Unlike the daily scan this NEVER clears the armed set: it only adds.

Signal only, read only market data: nothing here places an order.
"""
from __future__ import annotations

import datetime as dt
import json

from triggers import db as tdb
from utils.logger import get_logger

log = get_logger(__name__)

CANDLE_LIMIT = 320          # >= 206 complete 4h bars after the forming one is dropped
EXPIRY_HOURS = 4            # fires on the next poll; never lingers into the next 4h bar
MIN_STOP, MAX_STOP = 0.01, 0.60
COMPOSITE = 70.0


def _btc_daily(venue: str):
    """BTC daily closes, fetched fresh (the 6h regime cache can miss the day that just
    closed). Same venue route as the scan, then the shared cache as a fallback."""
    from utils.exchange import get_ohlcv
    try:
        df = get_ohlcv("BTC-USD", "1d", 400, exchange=venue)
        if df is not None and len(df) >= 200:
            return df["close"]
    except Exception as exc:                       # noqa: BLE001
        log.warning("ds4: BTC daily fetch failed (%s)", exc)
    try:
        from utils.btc_regime import btc_daily_close
        return btc_daily_close(force=True)
    except Exception as exc:                       # noqa: BLE001
        log.warning("ds4: BTC daily cache failed (%s)", exc)
        return None


def btc_regime_now(btc_close, now: dt.datetime) -> str:
    """BTC trend on the last daily bar closed before now; "NA" when that bar is missing."""
    import pandas as pd
    from skills.new_setups import btc_regime_4h
    if btc_close is None:
        return "NA"
    bar = pd.Timestamp(now).floor("4h") - pd.Timedelta(hours=4)   # the 4h bar that just closed
    return str(btc_regime_4h(btc_close, [bar]).iloc[0])


def detect_all(candles: dict, btc_close, now: dt.datetime, qv_factor: float) -> list[dict]:
    from skills.new_setups import latest_4h
    hits = []
    for sym, df in candles.items():
        try:
            ns = latest_4h(df, btc_close, now, qv_factor)
        except Exception as exc:                   # noqa: BLE001
            log.debug("ds4: detect failed for %s: %s", sym, exc)
            continue
        if ns:
            ns["symbol"] = sym
            ns["price"] = float(df["close"].iloc[-1])      # live (forming bar) price
            hits.append(ns)
    return hits


def run_ds4_scan(now: dt.datetime | None = None, *, fetch=None, arm: bool = True) -> dict:
    """Scan the Bybit perp universe on 4h candles and arm DS4 hits. Returns a summary.
    `fetch(symbols, timeframe, limit)` and `arm` exist for tests and dry runs."""
    from config import (AUTO_SCAN_PARAMS, CANDLE_VENUE, LIVE_VOLUME_FACTOR, RETIRED_SETUPS,
                        ENTRY_DRIFT_DOWN_MAX_PCT, ENTRY_DRIFT_UP_MAX_PCT, MAX_OPEN_POSITIONS,
                        MAX_STOP_PCT_BY_SETUP)
    from skills.new_setups import DIST4, DESCRIPTIONS, restop
    now = now or dt.datetime.utcnow()
    res = {"label": DIST4, "scanned": 0, "hits": [], "armed": [], "skipped": {}}

    # Switched off by hand? Auto decay rows are ignored for this setup (config.
    # DECAY_WATCH_MANUAL_ONLY), so only a manual switch off can stop it, and it is logged.
    from triggers.scan import effective_deactivated
    if DIST4 in effective_deactivated() or DIST4 in RETIRED_SETUPS:
        log.warning("ds4: %s is switched off (manual deactivation); nothing armed", DIST4)
        res["deactivated"] = True
        return res

    from utils import exchange as X
    source = AUTO_SCAN_PARAMS.get("source", "bybit_perps")
    venue = "bybit" if source == "bybit_perps" else CANDLE_VENUE
    qv_factor = float(LIVE_VOLUME_FACTOR) if source in ("pionex_perps", "bybit_perps",
                                                        "mexc_perps", "mexc") else 1.0
    btc = _btc_daily(venue)
    regime = btc_regime_now(btc, now)
    res["btc"] = regime
    if regime != "UP":
        # Pre-registered: no edge in MIXED or DOWN. Skip the 500 coin download entirely.
        log.info("ds4: BTC daily trend %s, DS4 only trades when UP; nothing scanned", regime)
        return res

    tickers = X.list_perp_symbols(venue)
    if not tickers:
        log.warning("ds4: empty universe for %s", venue)
        res["universe_empty"] = True
        return res
    if fetch is None:
        candles = X.get_ohlcv_batch(tickers, timeframe="4h", limit=CANDLE_LIMIT, exchange=venue)
    else:
        candles = fetch(tickers, "4h", CANDLE_LIMIT)
    res["scanned"] = len(candles)
    hits = detect_all(candles, btc, now, qv_factor)
    res["hits"] = [h["symbol"] for h in hits]
    log.info("ds4: %d hit(s) on %d coins (BTC %s): %s", len(hits), len(candles), regime,
             ", ".join(res["hits"]) or "none")
    if not hits or not arm:
        return res

    # Same arming filters as a daily DS (triggers/scan.run_scan_and_arm).
    try:
        from triggers.outcomes import track_from, _in_period, is_basket_capped
        _start = track_from()
        open_all = [t for t in tdb.get_fired_trades(open_only=True)
                    if t.get("taken") or _in_period(t, _start)]
        held = {t["symbol"] for t in open_all}
        n_open = sum(1 for t in open_all if t.get("taken") and not is_basket_capped(t))
    except Exception as exc:                       # noqa: BLE001
        log.warning("ds4: open trade lookup failed (%s)", exc)
        held, n_open = set(), 0
    try:
        active = {t["symbol"] for t in tdb.get_triggers("active")}
    except Exception:                              # noqa: BLE001
        active = set()
    slots = max(0, MAX_OPEN_POSITIONS - n_open)
    try:
        funding = X.get_funding_rates([h["symbol"] for h in hits])
    except Exception as exc:                       # noqa: BLE001
        log.warning("ds4: funding fetch failed (%s)", exc)
        funding = {}
    from triggers.scan import _crowded
    cap = MAX_STOP_PCT_BY_SETUP.get(DIST4, MAX_STOP * 100)
    expires = (dt.datetime.utcnow() + dt.timedelta(hours=EXPIRY_HOURS)).isoformat()   # from arm time
    skipped = res["skipped"]
    for h in hits:
        sym, price, sc = h["symbol"], h["price"], h["close"]
        why = None
        stop, tp = restop(price, h["atr"], h["trail_atr"], h["tp_r"], short=True)
        drift = (price / sc - 1) * 100 if sc else 0.0
        if sym in held:
            why = "held"
        elif sym in active:
            why = "already armed"
        elif slots <= 0:
            why = "max open positions"
        elif stop is None or not (MIN_STOP <= (stop - price) / price <= min(MAX_STOP, cap / 100)):
            why = "stop distance"
        elif drift < -ENTRY_DRIFT_DOWN_MAX_PCT or drift > ENTRY_DRIFT_UP_MAX_PCT:
            why = "moved"
        elif funding.get(sym) is not None and _crowded("short", funding[sym]):
            why = "crowded"
        else:
            # Sentinel's arm stage (agents/team.py), as Vesper's checker. Fails open.
            from agents.team import vet_ds4
            blocked = vet_ds4(sym, price, stop, regime, now)
            if blocked:
                why = "sentinel: " + "; ".join(blocked)
        if why:
            skipped[sym] = why
            continue
        cond = {"kind": "enter_now_short", "entry": price, "stop": stop, "target": None,
                "max_drift": ENTRY_DRIFT_DOWN_MAX_PCT / 100,
                "max_drift_up": ENTRY_DRIFT_UP_MAX_PCT / 100,
                "signal_close": sc, "atr": h["atr"], "trail_atr": h["trail_atr"],
                "tp_r": h["tp_r"], "tp": tp, "max_stop_pct": cap,
                "max_hold": h["max_hold"], "timeframe": "4h", "bar_open": h["bar_open"],
                "btc_trend": regime}
        tid = tdb.add_trigger(
            symbol=sym, condition_type="enter_now_short", condition_value=float(price),
            condition_json=json.dumps(cond), setup_label=DIST4, setup_category="momentum",
            direction="short", timeframe="4h", ref_price=price, entry=price, target=None,
            stop=stop, rr=h["tp_r"], composite=COMPOSITE, expires_at=expires,
            note=DESCRIPTIONS[DIST4])
        slots -= 1
        active.add(sym)
        res["armed"].append({"id": tid, "symbol": sym, "stop": stop, "price": price})
    log.info("ds4: armed %d (%s), skipped %s", len(res["armed"]),
             ", ".join(a["symbol"] for a in res["armed"]) or "none", skipped or "none")
    return res
