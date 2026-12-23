"""
Trade-Management Optimizer.

The validation showed the scanner's entries find turning points (high win rate)
but lose net (PF<1) because the exits are equity-tuned. This sweeps crypto trade
management — ATR stop width, target R-multiple vs trailing, max hold — with a
TRAIN/TEST split so we keep only management that generalises out-of-sample.

Efficiency: each coin's setup signals are computed ONCE (indicators are the
expensive part); every config just re-simulates the forward trade from those
signal bars. Mean-reversion setups additionally require price > 200-SMA
(Connors rule) — buying oversold in a downtrend is what bled the MR setups.
"""
from __future__ import annotations
import copy
import numpy as np
import pandas as pd
from backtesting.setup_validation import _indicators_at, ACTIONABLE_BUY_SETUPS, _MIN_HISTORY
from backtesting.crypto_validation import _apply_costs, save_validation, validated_setups
from backtesting.setup_validation import _aggregate, recommend_base_scores
from skills.scanner import classify_setup, trade_suggestion
from utils.exchange import get_ohlcv_batch
from utils.crypto_universe import get_top_crypto
from utils.logger import get_logger

log = get_logger(__name__)

# ── Per-setup management ──────────────────────────────────────────────────────
# Validation showed management must match the setup TYPE: breakouts need to let
# winners run (a trailing wide stop, no fixed target); mean-reversion and
# continuation entries do better cutting to a fixed target. A single global
# config actively kills one or the other, so each setup carries its own.
_TRAIL = {"name": "trail 3.5×ATR / 60b", "stop_mult": 3.5, "target_r": 99,
          "trailing": True, "max_hold": 60}
_TIGHT = {"name": "tight 2.0×ATR / 3R / 15b", "stop_mult": 2.0, "target_r": 3.0,
          "trailing": False, "max_hold": 15}

# Relative Strength Leader: bank half at +2R and move the rest to breakeven, then
# trail. Research (research/scaled_exits.py, 408 MEXC coins × 600d, 0.36% cost):
# PF 1.29 → 1.38, expectancy +0.028R → +0.058R, better in BOTH halves of the
# history. The other setups were not improved by partial exits, so they're unchanged.
_TRAIL_HALF_2R = {**_TRAIL, "name": "trail 3.5×ATR / 60b · ½ off at 2R → breakeven",
                  "partial": {"frac": 0.5, "at_r": 2.0, "breakeven": True}}

SETUP_MANAGEMENT = {
    # Fresh breakouts + leaders → let winners run.
    "Donchian Breakout (55d)":   _TRAIL,
    "Volume Breakout":           _TRAIL,
    "Squeeze Breakout":          _TRAIL,
    "Relative Strength Leader":  _TRAIL_HALF_2R,
    # Shorts mirror the longs: breakdown/rel-weakness trail; MR/Williams tight.
    "Breakdown Short (55d low)":          _TRAIL,
    "Relative Weakness Short":            _TRAIL,
    "MR Short (overbought in downtrend)": _TIGHT,
    "Williams %R Overbought Short":       _TIGHT,
    # Oct 2026 research setups (skills/new_setups.py). Distribution Short trails
    # like a breakdown; the bounce fade has its own exact plan per signal (stop
    # above the 7-day high, target the 20 EMA), carried on each signal as _plan.
    "Distribution Short":    _TRAIL,
    # research/always_on: same rules on 4h candles, trail 3.5 x 4h ATR, 2R, 10 days.
    "Distribution Short 4h": {**_TRAIL, "name": "trail 3.5×ATR(4h) / TP 2R / 10 days",
                              "max_hold": 10},
    "Downtrend Bounce Fade": {"name": "stop 0.25 ATR over 7-day high / target 20 EMA / 10b",
                              "stop_mult": None, "target_r": None, "trailing": False,
                              "max_hold": 10,
                              "note": "Manage: stop just above the 7-day high, take profit "
                                      "at the 20 EMA, hold up to 10 days."},
    # Everything else (mean-reversion + continuation) → tight fixed target.
}

# Setup labels that are SHORTS (direction = short) — used by the backtest to
# simulate them inverted and by the scanner to arm them as futures/perp signals.
SHORT_SETUPS = {
    "Breakdown Short (55d low)", "Relative Weakness Short",
    "MR Short (overbought in downtrend)", "Williams %R Overbought Short",
    "Distribution Short", "Downtrend Bounce Fade", "Distribution Short 4h",
}
DEFAULT_MANAGEMENT = _TIGHT


def management_for(label: str) -> dict:
    """The validated trade-management config for a given setup label."""
    return SETUP_MANAGEMENT.get(label, DEFAULT_MANAGEMENT)


# Management configs to sweep (200-SMA filter for MR is always on).
CONFIGS = [
    {"name": "baseline 2.0×ATR / 2R / 20b",  "stop_mult": 2.0, "target_r": 2.0, "trailing": False, "max_hold": 20},
    {"name": "wider 3.0×ATR / 3R / 30b",     "stop_mult": 3.0, "target_r": 3.0, "trailing": False, "max_hold": 30},
    {"name": "let-run 2.5×ATR / 4R / 40b",   "stop_mult": 2.5, "target_r": 4.0, "trailing": False, "max_hold": 40},
    {"name": "trail 2.5×ATR / 40b",          "stop_mult": 2.5, "target_r": 99,  "trailing": True,  "max_hold": 40},
    {"name": "trail 3.5×ATR / 60b",          "stop_mult": 3.5, "target_r": 99,  "trailing": True,  "max_hold": 60},
    {"name": "tight 2.0×ATR / 3R / 15b",     "stop_mult": 2.0, "target_r": 3.0, "trailing": False, "max_hold": 15},
]


def _simulate(close, high, low, i, ind, cfg) -> dict | None:
    """
    Simulate one trade forward from bar i under a management config. Longs and
    shorts (label in SHORT_SETUPS): a short's stop is ABOVE entry, target BELOW,
    the trailing stop ratchets DOWN, and P&L is inverted.
    """
    atr = ind.get("atr")
    entry = ind["price"]
    if not atr or atr <= 0:
        return None
    is_short = ind.get("_label") in SHORT_SETUPS
    plan = ind.get("_plan")
    if plan:
        return _simulate_plan(close, high, low, i, ind, plan)
    n = len(close)
    exit_p, reason, k = None, "time", 0
    part = cfg.get("partial") or {}
    p_frac, p_r, p_be = part.get("frac", 0.0), part.get("at_r"), part.get("breakeven")
    took = 0.0                                   # fraction already banked
    booked = 0.0                                 # frac × signed $ move booked

    if not is_short:
        stop = entry - cfg["stop_mult"] * atr
        risk = entry - stop
        if risk <= 0:
            return None
        target = entry + cfg["target_r"] * risk
        trail = stop
        for k in range(1, cfg["max_hold"] + 1):
            j = i + k
            if j >= n:
                k -= 1; break
            hi, lo, cl = float(high.iloc[j]), float(low.iloc[j]), float(close.iloc[j])
            cur_stop = trail if cfg["trailing"] else stop
            if lo <= cur_stop:
                exit_p, reason = cur_stop, "stop"; break
            if p_r and not took and hi >= entry + p_r * risk:
                took = p_frac
                booked += p_frac * (p_r * risk)
                if p_be:
                    stop = max(stop, entry)
                    trail = max(trail, entry)
            if hi >= target:
                exit_p, reason = target, "target"; break
            if cfg["trailing"]:
                new_stop = cl - cfg["stop_mult"] * atr
                if new_stop > trail:
                    trail = new_stop
        if exit_p is None:
            exit_p = float(close.iloc[min(i + max(k, 1), n - 1)])
        move = booked + (1 - took) * (exit_p - entry)
        ret_pct = move / entry * 100
        r_mult = move / risk
    else:
        stop = entry + cfg["stop_mult"] * atr        # stop ABOVE for a short
        risk = stop - entry
        if risk <= 0:
            return None
        target = entry - cfg["target_r"] * risk
        trail = stop
        for k in range(1, cfg["max_hold"] + 1):
            j = i + k
            if j >= n:
                k -= 1; break
            hi, lo, cl = float(high.iloc[j]), float(low.iloc[j]), float(close.iloc[j])
            cur_stop = trail if cfg["trailing"] else stop
            if hi >= cur_stop:                        # stop hit (price rose)
                exit_p, reason = cur_stop, "stop"; break
            if p_r and not took and lo <= entry - p_r * risk:
                took = p_frac
                booked += p_frac * (p_r * risk)
                if p_be:
                    stop = min(stop, entry)
                    trail = min(trail, entry)
            if lo <= target:                          # target hit (price fell)
                exit_p, reason = target, "target"; break
            if cfg["trailing"]:
                new_stop = cl + cfg["stop_mult"] * atr
                if new_stop < trail:
                    trail = new_stop
        if exit_p is None:
            exit_p = float(close.iloc[min(i + max(k, 1), n - 1)])
        # Short return on notional = (entry - exit)/entry, capped at +100% (price
        # to zero). NOT (entry/exit - 1), which is unbounded and inflates PF when
        # a coin crashes toward zero.
        move = booked + (1 - took) * (entry - exit_p)
        ret_pct = move / entry * 100
        r_mult = move / risk

    return {"setup": ind["_label"], "win": ret_pct > 0, "ret_pct": ret_pct,
            "r_mult": r_mult, "bars_held": k, "reason": reason}


def _simulate_plan(close, high, low, i, ind, plan) -> dict | None:
    """Exact plan from skills/new_setups.py (short only): fixed stop, optional
    fixed target, optional ATR trail off the close, max hold."""
    entry, atr = ind["price"], ind["atr"]
    stop, target = plan["stop"], plan.get("target")
    trail, max_hold = plan.get("trail_atr"), int(plan.get("max_hold") or 15)
    risk = stop - entry
    if risk <= 0:
        return None
    n, exit_p, reason, k = len(close), None, "time", 0
    for k in range(1, max_hold + 1):
        j = i + k
        if j >= n:
            k -= 1; break
        hi, lo, cl = float(high.iloc[j]), float(low.iloc[j]), float(close.iloc[j])
        if hi >= stop:
            exit_p, reason = stop, "stop"; break
        if target is not None and lo <= target:
            exit_p, reason = target, "target"; break
        if trail:
            stop = min(stop, cl + trail * atr)
    if exit_p is None:
        exit_p = float(close.iloc[min(i + max(k, 1), n - 1)])
    move = entry - exit_p
    return {"setup": ind["_label"], "win": move > 0, "ret_pct": move / entry * 100,
            "r_mult": move / risk, "bars_held": k, "reason": reason}


def _signals(close, high, low, volume=None, btc_close=None) -> list[tuple[int, dict]]:
    """Precompute actionable BUY signal bars once (the expensive indicator pass)."""
    if btc_close is not None:
        btc_close = btc_close.reindex(close.index).ffill()
    # Oct 2026 research setups, computed once per coin with the live-scan code.
    from skills import new_setups
    ns = None
    try:
        frame = pd.DataFrame({"close": close, "high": high, "low": low,
                              "volume": volume if volume is not None else np.nan})
        ns = new_setups.detect(frame, btc_close)
    except Exception as exc:                         # noqa: BLE001
        log.debug("new_setups detect failed: %s", exc)
    out = []
    for i in range(_MIN_HISTORY, len(close) - 1):
        ind = _indicators_at(close, high, low, i, volume, btc_close)
        if ind is None:
            continue
        if ns is not None and ns["label"].iat[i]:
            ind = dict(ind)
            ind["_label"] = ns["label"].iat[i]
            ind["atr"] = float(ns["atr"].iat[i])
            ind["_plan"] = {"stop": float(ns["stop"].iat[i]),
                            "target": None if pd.isna(ns["target"].iat[i]) else float(ns["target"].iat[i]),
                            "trail_atr": None if pd.isna(ns["trail_atr"].iat[i]) else float(ns["trail_atr"].iat[i]),
                            "max_hold": int(ns["max_hold"].iat[i])}
            out.append((i, ind))
            continue
        label, _d, cat = classify_setup(
            ind["price"], ind["sma50"], ind["sma200"], ind["rsi"], ind["mom3m"],
            ind["bb_pct"], ind["zscore"], ind["williams_r"], ind["rsi2"],
            vol_ratio=ind["vol_ratio"], donch_hi20=ind["donch_hi20"],
            donch_hi55=ind["donch_hi55"], donch_lo20=ind["donch_lo20"],
            donch_lo55=ind["donch_lo55"], squeeze=ind["squeeze"],
            rel_strength=ind["rel_strength"],
        )
        is_short = label in SHORT_SETUPS
        if label not in ACTIONABLE_BUY_SETUPS and not is_short:
            continue
        # Connors rule: MR LONG only above the 200-SMA (shorts are below by design).
        if not is_short and cat == "mean_reversion" and not (ind["price"] > ind["sma200"]):
            continue
        ts = trade_suggestion(label, ind["price"], ind["sma50"], ind["sma200"],
                              ind["bb_upper"], ind["bb_mid"], ind["bb_lower"],
                              ind["rsi"], ind["mom3m"], ind["atr"])
        want = "SELL" if is_short else "BUY"
        if ts.get("action") != want:
            continue
        ind = dict(ind); ind["_label"] = label
        out.append((i, ind))
    return out


def _pool(trades: list[dict]) -> dict:
    if not trades:
        return {"n": 0, "pf": 0.0, "exp_r": 0.0, "win": 0.0}
    gw = sum(t["ret_pct"] for t in trades if t["ret_pct"] > 0)
    gl = abs(sum(t["ret_pct"] for t in trades if t["ret_pct"] <= 0))
    pf = (gw / gl) if gl > 0 else (99.0 if gw > 0 else 0.0)
    return {"n": len(trades), "pf": round(pf, 3),
            "exp_r": round(float(np.mean([t["r_mult"] for t in trades])), 3),
            "win": round(sum(t["win"] for t in trades) / len(trades) * 100, 1)}


def _btc_close(days: int, exchange: str | None = None):
    """
    BTC daily closes for the relative-strength leg. BTC is fungible across venues,
    so use the full fallback CHAIN (never a single pinned exchange) — a one-venue
    hiccup must not silently zero the whole relative-strength leg.
    """
    from utils.exchange import get_ohlcv
    for _try in range(3):
        try:
            df = get_ohlcv("BTC-USD", "1d", limit=days)   # exchange=None → fallback chain
            if not df.empty and len(df) >= 60:
                return df["close"]
        except Exception:                          # noqa: BLE001
            pass
    log.warning("_btc_close: BTC fetch failed after retries — rel-strength leg disabled this run")
    return None


def _universe(source: str, universe_size: int, max_coins: int) -> tuple[list[str], str | None]:
    """Resolve the backtest universe. 'mexc' = MEXC's tradeable USDT spot pairs
    (candles pinned to MEXC); otherwise CoinGecko top-N by market cap."""
    if source == "mexc_perps":
        from utils.exchange import list_perp_symbols
        return list_perp_symbols("mexc")[:max_coins], "mexc"
    if source == "mexc":
        from utils.exchange import list_spot_symbols
        return list_spot_symbols("mexc")[:max_coins], "mexc"
    return get_top_crypto(universe_size), None


def optimize(universe_size: int = 40, days: int = 600,
             cost_pct: float = 0.36, train_frac: float = 0.7,
             source: str = "top_mcap", max_coins: int = 500) -> dict:
    """
    Sweep management configs. Returns configs ranked by out-of-sample (test) PF.
    `source`: "top_mcap" (default) or "mexc" (validate on the real MEXC universe,
    capped at `max_coins` for tractable runtime).
    """
    tickers, exchange = _universe(source, universe_size, max_coins)
    data = get_ohlcv_batch(tickers, timeframe="1d", limit=days, exchange=exchange)
    btc = _btc_close(days, exchange)

    # Precompute signals + train/test split index per coin.
    prepared = []
    for sym, df in data.items():
        if len(df) < _MIN_HISTORY + 20:
            continue
        close, high, low = df["close"], df["high"], df["low"]
        vol = df["volume"] if "volume" in df.columns else None
        sigs = _signals(close, high, low, vol, btc)
        split = int(len(close) * train_frac)
        prepared.append((close, high, low, sigs, split))

    results = []
    for cfg in CONFIGS:
        train, test = [], []
        for close, high, low, sigs, split in prepared:
            for i, ind in sigs:
                t = _simulate(close, high, low, i, ind, cfg)
                if t is None:
                    continue
                (train if i < split else test).append(t)
        train = _apply_costs(train, cost_pct)
        test = _apply_costs(test, cost_pct)
        results.append({"config": cfg, "train": _pool(train), "test": _pool(test)})

    results.sort(key=lambda r: -r["test"]["pf"])
    log.info("optimize: best test PF %.2f (%s)", results[0]["test"]["pf"], results[0]["config"]["name"])
    return {"results": results, "meta": {"coins": len(prepared), "source": source,
            "days": days, "cost_pct": cost_pct, "train_frac": train_frac}}


def apply_config(cfg: dict, universe_size: int = 40, days: int = 600,
                 cost_pct: float = 0.36, min_n: int = 25,
                 source: str = "top_mcap", max_coins: int = 500) -> dict:
    """
    Re-run full validation under `cfg` (all history), per setup, and SAVE it so
    the scanner's edge gate uses the optimized management. Returns the validation.
    """
    tickers, exchange = _universe(source, universe_size, max_coins)
    data = get_ohlcv_batch(tickers, timeframe="1d", limit=days, exchange=exchange)
    btc = _btc_close(days, exchange)
    trades = []
    for sym, df in data.items():
        if len(df) < _MIN_HISTORY + 20:
            continue
        close, high, low = df["close"], df["high"], df["low"]
        vol = df["volume"] if "volume" in df.columns else None
        for i, ind in _signals(close, high, low, vol, btc):
            t = _simulate(close, high, low, i, ind, cfg)
            if t is not None:
                trades.append(t)
    trades = _apply_costs(trades, cost_pct)
    stats = _aggregate(trades)
    res = {
        "stats": stats,
        "recommended": recommend_base_scores(stats, min_n=min_n),
        "validated": sorted(validated_setups(stats, min_n=min_n)),
        "meta": {"universe_requested": len(tickers), "coins_with_data": len(data),
                 "total_trades": len(trades), "source": source,
                 "params": {"days": days, "cost_pct": cost_pct, "management": cfg}},
    }
    save_validation(res)
    return res


def validate_per_setup(universe_size: int = 40, days: int = 600,
                       cost_pct: float = 0.36, min_n: int = 25,
                       source: str = "top_mcap", max_coins: int = 500,
                       save: bool = True) -> dict:
    """
    Full-history validation where EACH setup is simulated under its own management
    (SETUP_MANAGEMENT / DEFAULT_MANAGEMENT) — breakouts trailing, the rest tight.
    Returns per-setup stats AND the per-setup management map. With `save=True`
    (the baseline/manual path) it overwrites the validation JSON, ARMING whatever
    passes. The scheduled revalidation job calls it with `save=False` — it wants
    fresh stats only and applies the asymmetric decay rules itself, never
    auto-arming.
    """
    tickers, exchange = _universe(source, universe_size, max_coins)
    data = get_ohlcv_batch(tickers, timeframe="1d", limit=days, exchange=exchange)
    btc = _btc_close(days, exchange)
    by_setup: dict[str, list] = {}
    for sym, df in data.items():
        if len(df) < _MIN_HISTORY + 20:
            continue
        close, high, low = df["close"], df["high"], df["low"]
        vol = df["volume"] if "volume" in df.columns else None
        for i, ind in _signals(close, high, low, vol, btc):
            label = ind["_label"]
            t = _simulate(close, high, low, i, ind, management_for(label))
            if t is not None:
                by_setup.setdefault(label, []).append(t)

    all_trades = []
    for label, tr in by_setup.items():
        by_setup[label] = _apply_costs(tr, cost_pct)
        all_trades.extend(by_setup[label])
    stats = _aggregate(all_trades)
    validated = sorted(validated_setups(stats, min_n=min_n))
    # Per-setup management for the setups that passed (what the scanner will use).
    mgmt_by_setup = {label: management_for(label) for label in validated}
    res = {
        "stats": stats,
        "recommended": recommend_base_scores(stats, min_n=min_n),
        "validated": validated,
        "management_by_setup": mgmt_by_setup,
        "meta": {"universe_requested": len(tickers), "coins_with_data": len(data),
                 "total_trades": len(all_trades), "source": source,
                 "per_setup_management": True,
                 "params": {"days": days, "cost_pct": cost_pct,
                            "management": DEFAULT_MANAGEMENT}},
    }
    if save:
        save_validation(res)
    log.info("validate_per_setup: %d trades, validated %s (saved=%s)",
             len(all_trades), validated, save)
    return res
