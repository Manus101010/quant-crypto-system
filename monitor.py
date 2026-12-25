#!/usr/bin/env python3
"""
QuantCore Monitor — standalone always-on trigger watcher.

Runs OUTSIDE Streamlit (tmux / systemd on a cheap always-on host). On each poll
it evaluates every active trigger armed by the scanner and, when a condition is
met, pushes a Telegram alert to the user's phone and marks the trigger fired.

SIGNAL ONLY: this process reads public market data (ccxt, read-only) and sends
notifications. It never places orders, holds keys, or touches an account.

Usage:
    python monitor.py                 # default 180s poll
    python monitor.py --interval 60   # 1-minute poll
    python monitor.py --once          # single pass then exit (for testing/cron)

Rate limits: symbols are batched per poll (one price fetch for all price
triggers; grouped candle fetches for indicator triggers). ccxt paces each venue.
"""
from __future__ import annotations
import time
import argparse
import json
import datetime
import numpy as np
import pandas as pd

from triggers import db as tdb
from utils import exchange
from utils import telegram
from utils.logger import get_logger

log = get_logger("monitor")

_MIN_INTERVAL = 60          # respect exchange rate limits
_CANDLE_LIMIT = 120


def _rsi_series(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _fmt_price(p) -> str:
    if p is None:
        return "—"
    p = float(p)
    if p < 0.01:  return f"${p:.6f}"
    if p < 1:     return f"${p:.4f}"
    if p < 100:   return f"${p:.2f}"
    return f"${p:,.2f}"


# One plain-English line per setup: what kind of trade this is.
_SETUP_PLAIN = {
    "Momentum Runner":            "a coin in a strong uptrend making a fresh push higher",
    "Relative Strength Leader":   "a coin that's been beating Bitcoin — a market leader",
    "Donchian Breakout (55d)":    "a breakout to a new 55-day high",
    "Breakdown Short (55d low)":  "a downtrending coin breaking to a new 55-day low",
    "RSI-2 Pullback (Connors)":   "a short, sharp dip inside an uptrend",
    "BB Bounce Setup":            "a dip to the bottom of its normal range",
    "Williams %R Oversold":       "a dip to an oversold level inside an uptrend",
    "Distribution Short":         "a coin that ran up hard, went quiet and is slipping to the bottom of its range",
    "Downtrend Bounce Fade":      "a sharp bounce in a downtrending coin that is losing steam",
    "Distribution Short 4h":      ("on the 4 hour chart, a coin that ran up hard, went quiet and is "
                                   "slipping to the bottom of its range, while Bitcoin is in an uptrend"),
}


_NO_GRID = {"Distribution Short", "Downtrend Bounce Fade", "Distribution Short 4h"}


def _why_plain(trg: dict) -> str:
    """Why it fired, in words (instead of RSI/indicator shorthand)."""
    try:
        cond = json.loads(trg.get("condition_json") or "{}")
    except Exception:                               # noqa: BLE001
        cond = {}
    kind, lvl = cond.get("kind"), cond.get("level")
    if kind == "breakout":
        return (f"Price just pushed above {_fmt_price(lvl)} — the level it was waiting for — "
                f"and the move isn't overheated yet.")
    if kind == "breakdown":
        return (f"Price just dropped below {_fmt_price(lvl)} — the level it was waiting for — "
                f"and it isn't oversold yet.")
    if kind == "mr_reversal":
        return "It had sold off hard and has just started to bounce back up."
    if kind == "mr_reversal_short":
        return "It had run up too far and has just started to turn back down."
    if kind == "enter_now_short":
        if cond.get("timeframe") == "4h":
            return "The last 4 hour candle completed the setup. The research enters right away."
        return "Yesterday's daily close completed the setup. The research enters right away."
    return "Its trigger condition was met."


def _pct(a, b) -> str:
    return f"{(b / a - 1) * 100:+.1f}%" if a and b else ""


def _alert_text(trg: dict, price: float, reason: str) -> str:
    """Compact Bybit order card (6 Nov 2026 compact form; 22 Nov 2026 back to Bybit)."""
    short = (trg.get("direction") or "long") == "short"
    coin = trg["symbol"].replace("-USD", "")
    label = trg.get("setup_label") or "setup"
    stop, target, tp = trg.get("stop"), trg.get("target"), trg.get("tp")
    f = _fmt_price
    try:
        from triggers.scan import _management_params
        m = _management_params(label) or {}
    except Exception:                               # noqa: BLE001
        m = {}
    trailing = bool(m.get("trailing")) and not target
    take = target or tp
    risk = abs(price - stop) if stop else 0
    try:
        from config import ENTRY_MAX_SLIP_PCT
    except Exception:                               # noqa: BLE001
        ENTRY_MAX_SLIP_PCT = 0.3
    # Worst fill: lower for a short, higher for a long (wider stop, breaks sizing).
    cap = price * (1 + (-ENTRY_MAX_SLIP_PCT if short else ENTRY_MAX_SLIP_PCT) / 100)

    lines = [f"{'🔴 <b>SHORT' if short else '🟢 <b>LONG'} {coin}</b> on Bybit",
             f"<i>{label}: {_SETUP_PLAIN.get(label, 'a validated setup')}</i>", ""]
    lines.append(f"Entry: <b>{f(price)}</b> (skip if {'below' if short else 'above'} {f(cap)})")
    if stop:
        lines.append(f"Stop loss: <b>{f(stop)}</b> ({_pct(price, stop)})")
    if take and risk:
        lines.append(f"Take profit: <b>{f(take)}</b> ({_pct(price, take)}, {abs(price - take) / risk:.0f}x your risk)")
    pos = None
    try:
        from triggers.outcomes import planned_position
        pos = planned_position(price, stop)
    except Exception:                               # noqa: BLE001
        pass
    if pos:
        lines.append(f"Size: <b>${pos['margin']:.0f} margin at {pos['leverage']}x</b>, Isolated")
    blocked = _risk_block()
    if blocked:
        lines += ["", blocked]
    st_ = _backtest_stats(label)
    if st_:
        lines += ["", st_]
    how = [f"On Bybit: Derivatives, {coin}USDT perpetual, {'Sell / Short' if short else 'Buy / Long'}, "
           f"Limit {f(price)}, tick TP/SL and enter the stop"
           + (" and take profit." if take else ".")]
    if trailing:
        how.append("I'll message you each time the stop should move down." if short
                   else "I'll message you each time the stop should move up.")
    if m.get("max_hold"):
        how.append(f"Close it after {int(m['max_hold'])} days if neither the stop nor take profit has hit.")
    lines += [""] + how
    lines.append(f"Took it? Send /took {coin}")
    return "\n".join(lines)


def _risk_block() -> str:
    """Only speaks when the trade should be skipped (daily cap, 1R lock, heat full)."""
    try:
        from guard.ledger import Ledger
        led = Ledger()
        if led.day().get("cap_hit"):
            return "🛑 <b>Skip this one.</b> Daily loss limit reached; back tomorrow."
    except Exception:                               # noqa: BLE001
        pass
    try:
        from triggers.outcomes import portfolio_heat
        if portfolio_heat()["next_risk"] <= 0:
            return "⚠️ <b>Skip this one.</b> Your open trades already use your full risk limit."
    except Exception:                               # noqa: BLE001
        pass
    return ""


def _backtest_stats(label: str) -> str:
    """One line: odds from the backtest, in plain words. No dollar amounts."""
    try:
        from backtesting.crypto_validation import load_validation
        st_ = ((load_validation() or {}).get("stats") or {}).get(label)
        if not st_ or not st_.get("avg_loss"):
            return ""
        in_r = st_.get("avg_unit") == "R"
        win_r = st_["avg_win"] if in_r else st_["avg_win"] / abs(st_["avg_loss"])
        return (f"Past {st_['n']:,} trades: {st_['win_rate'] * 100:.0f}% won, "
                f"winners averaged {win_r:.1f}x the risk.")
    except Exception:                               # noqa: BLE001
        return ""


def _projection_line(trg: dict, price: float, label: str) -> str:
    """What to expect, from this setup's backtest: odds of a win, the typical
    winner as a multiple of the risk → a price and $ figure for THIS trade."""
    try:
        from backtesting.crypto_validation import load_validation
        from triggers.outcomes import portfolio_heat
        st_ = ((load_validation() or {}).get("stats") or {}).get(label)
        stop = trg.get("stop")
        if not st_ or not stop or not st_.get("avg_loss"):
            return ""
        wr = st_["win_rate"]
        in_r = st_.get("avg_unit") == "R"           # research entries store R, not %
        win_r = st_["avg_win"] if in_r else st_["avg_win"] / abs(st_["avg_loss"])
        loss_r = abs(st_["avg_loss"]) if in_r else 1.0
        short = (trg.get("direction") or "long") == "short"
        dist = abs(price - stop)
        px = price - win_r * dist if short else price + win_r * dist
        risk = portfolio_heat()["next_risk"] or portfolio_heat()["risk_per_trade"]
        try:     # the $ this sized position actually risks (integer leverage floor)
            from triggers.outcomes import planned_position
            pp = planned_position(price, stop)
            if pp:
                risk = min(risk, pp["risk_usd"])
        except Exception:                           # noqa: BLE001
            pass
        odds = f"{wr * 100:.0f}% of trades"
        days = st_.get("median_bars_held")
        rest = (f"The losers averaged ≈ −${loss_r * risk:,.2f}" if in_r
                else f"The rest usually hit the stop (≈ −${risk:,.0f})")
        return (f"📈 <b>What to expect</b> (backtest, {st_['n']:,} past trades): {odds} win. "
                f"Winners averaged ~{win_r:.1f}× the risk → around {_fmt_price(px)} "
                f"({_pct(price, px)}), ≈ +${win_r * risk:,.0f}"
                + (f", usually within ~{days:.0f} days" if days else "")
                + f". {rest}.")
    except Exception as exc:                        # noqa: BLE001
        log.debug("projection failed: %s", exc)
        return ""


def _bybit_block(trg: dict, price: float, m: dict) -> str:
    """The exact Bybit order form: limit entry with a slippage cap, SL by Mark
    price, TP as a limit, partial TP, and the native trailing stop (distance +
    activation price from config.BYBIT_TRAIL). Size/leverage: _sizing_line."""
    try:
        from config import BYBIT_TRAIL, ENTRY_MAX_SLIP_PCT
        stop, target = trg.get("stop"), trg.get("target")
        if not stop or not price:
            return ""
        short = (trg.get("direction") or "long") == "short"
        sg = -1 if short else 1
        risk = abs(price - stop)
        part = m.get("partial") or {}
        trailing = bool(m.get("trailing")) and not target
        f = _fmt_price
        cap = price * (1 + sg * ENTRY_MAX_SLIP_PCT / 100)
        out = [f"⚙️ <b>On Bybit</b> (USDT perp · isolated · {'Short' if short else 'Long'}):",
               f"1. <b>Entry</b>: Limit {'Sell' if short else 'Buy'} at <b>{f(price)}</b> "
               f"(or Market if it's still within {ENTRY_MAX_SLIP_PCT:g}% — skip it beyond {f(cap)})",
               f"2. <b>Stop-loss</b>: trigger <b>{f(stop)}</b>, trigger by <b>Mark price</b>, Market close"]
        n = 3
        tp = trg.get("tp")
        if target:
            out.append(f"{n}. <b>Take-profit</b>: trigger <b>{f(target)}</b>, Limit at {f(target)} (whole position)")
            n += 1
        elif tp:
            tpr = abs(price - tp) / risk if risk else 0
            out.append(f"{n}. <b>Take-profit</b>: trigger <b>{f(tp)}</b> ({tpr:.0f}R, {_pct(price, tp)}), "
                       f"trigger by Last price, Market close, whole position (set it with the trailing stop)")
            n += 1
        if part.get("at_r"):
            ppx = price + sg * part["at_r"] * risk
            out.append(f"{n}. <b>Partial TP</b> (TP/SL → Partial): {part.get('frac', 0.5) * 100:.0f}% of the "
                       f"position at <b>{f(ppx)}</b>; after it fills, move the stop-loss to <b>{f(price)}</b> (entry)")
            n += 1
        if trailing:
            cfg = BYBIT_TRAIL.get(trg.get("setup_label") or "", BYBIT_TRAIL["default"])
            try:
                atr = float(json.loads(trg.get("condition_json") or "{}").get("atr") or 0)
            except Exception:                       # noqa: BLE001
                atr = 0.0
            if atr <= 0:
                atr = risk / float(m.get("stop_mult") or 1.0)
            dist = (cfg["k_atr"] * atr) if cfg.get("k_atr") else risk
            act_r = float(cfg.get("activate_r") or 0)
            act = price + sg * act_r * risk
            out.append(f"{n}. <b>Trailing stop</b>: distance <b>{f(dist)}</b> ({dist / price * 100:.1f}%)"
                       + (f", <b>activation price {f(act)}</b> (+{act_r:g}R)" if act_r else ", no activation price (trail from entry)"))
        out.append("Bybit then manages the exit by itself — no need to watch it.")
        return "\n".join(out)
    except Exception as exc:                        # noqa: BLE001 — never block an alert
        log.debug("bybit block failed: %s", exc)
        return ""


def _grid_block(trg: dict, price: float, m: dict) -> str:
    """Optional Bybit futures grid-bot version of the same trade (same stop, same
    worst-case $ loss)."""
    try:
        from desk.gridplan import grid_for_signal
        from triggers.outcomes import portfolio_heat
        from config import POSITION_MARGIN_USD, MAX_LOSS_PCT_OF_MARGIN
        risk = portfolio_heat()["next_risk"]
        if risk <= 0:
            return ""
        stop = trg.get("stop")
        atr = abs(price - stop) / float(m.get("stop_mult") or 3.0) if stop else None
        # Same rule as the plain trade: $50 margin, worst case <= 25% of it.
        g = grid_for_signal(trg.get("direction") or "long", price, stop,
                            trg.get("target"), atr, risk, margin_usd=POSITION_MARGIN_USD,
                            max_loss_pct=MAX_LOSS_PCT_OF_MARGIN)
        if g.get("loss_cap"):
            return ""                              # would lose > 25% of margin: hidden
        if not g.get("ok"):
            return f"🤖 <b>Grid bot:</b> not suggested here ({g.get('note', '')})."
        f = _fmt_price
        below = "below" if g["mode"] == "Long" else "above"
        gap = abs(g["stop_loss"] - g["liq_est"]) / g["stop_loss"] * 100
        tp = (f"• Take-profit price: {f(g['take_profit'])}" if g["take_profit"] else
              "• Take-profit price: leave empty (trailing trade — I'll tell you when to stop it)")
        return "\n".join([
            "🤖 <b>Or run it as a Bybit futures grid bot</b> (profits from the swings):",
            "⚠️ <i>Not edge tested: grids failed the backtest (0 of 1,440 configs passed). "
            "Optional, your call, never bigger than the plain trade.</i>",
            f"• Mode: <b>{g['mode']}</b> · Leverage: <b>{g['leverage']}×</b> (isolated)",
            f"• Price range: {f(g['lower'])} – {f(g['upper'])} · <b>{g['grids']} grids</b> "
            f"(~{g['step_pct']:.1f}% apart, ~{g['net_per_grid_pct']:.1f}% ≈ "
            f"${g['notional'] / g['grids'] * g['net_per_grid_pct'] / 100:,.2f} profit per completed swing)",
            f"• Investment: about <b>${g['margin']:,.0f}</b>",
            f"• Stop-loss price: <b>{f(g['stop_loss'])}</b> (set it in the bot's TP/SL settings)",
            tp,
            f"• Liquidation ≈ {f(g['liq_est'])} ({gap:.0f}% {below} your stop, so the stop hits first). "
            "Check the bot's own figure is also past your stop before starting.",
            f"Worst case (every grid order filled, then stopped): lose ~${g['worst_loss']:.0f}. "
            "Tick \"Took it\" and I'll message you to shut the bot off if the stop is hit.",
        ])
    except Exception as exc:                        # noqa: BLE001 — never block an alert
        log.debug("grid block failed: %s", exc)
        return ""


def _sizing_line(trg: dict, price: float) -> str:
    """How much to buy so a stop-out loses your set risk (fits the heat budget)."""
    try:
        from triggers.outcomes import portfolio_heat
        h = portfolio_heat()
        stop = trg.get("stop")
        if not stop or not price:
            return ""
        frac = abs(price - stop) / price
        if frac <= 0:
            return ""
        budget = (f"🔥 Money at risk in trades you've taken: ${h['open_risk']:.0f} "
                  f"of your ${h['cap']:.0f} limit")
        try:                                      # guard: daily cap and 1R lock
            from guard.ledger import Ledger
            led = Ledger()
            if led.day().get("cap_hit"):
                return "🛑 <b>Daily loss cap hit.</b> Guard shut until midnight Sydney. Skip this one."
            lock = led.max_loss_for_next()
            if lock:
                budget += f"\n🔒 1R lock after a stop out: this trade risks at most ${lock:.2f}, never more."
        except Exception as exc:                  # noqa: BLE001
            log.debug("guard sizing check failed: %s", exc)
        if h["next_risk"] <= 0:
            return (f"{budget}\n⚠️ <b>You're at your limit</b> — skip this one, or wait "
                    f"until an open trade is closed or safe.")
        from config import (POSITION_MARGIN_USD, MAX_LOSS_PCT_OF_MARGIN, ENTRY_MAX_SLIP_PCT)
        from triggers.outcomes import planned_position
        coin = trg["symbol"].replace("-USD", "")
        # Fixed margin, leverage chosen so the WORST allowed case (entry filled at
        # the slip cap, plus round-trip fees) loses at most MAX_LOSS_PCT of it.
        # Same rule the close alert uses to report the actual $ (outcomes.py).
        pp = planned_position(price, stop)
        lev, worst = pp["leverage"], pp["worst_loss"] / pp["notional"]
        if pp["margin"] < POSITION_MARGIN_USD:
            # Wide stop: no leverage and a smaller position, so a stop-out still
            # loses only your max (25% of the normal $50 margin = $12.50).
            pos = pp["notional"]
            loss = pp["worst_loss"]
            if loss > h["next_risk"] + 1e-9:
                return (f"{budget}\n⚠️ <b>You're at your limit</b> — skip this one, or wait "
                        f"until an open trade is closed or safe.")
            return (f"💰 <b>Size:</b> <b>${pos:,.0f} margin at 1x</b> (isolated) = a ${pos:,.0f} "
                    f"position in {coin}. Smaller than usual because the stop is wide "
                    f"({frac * 100:.0f}% away).\n"
                    f"    If the stop hits you lose ~${pos * frac:,.2f}, at most ~${loss:,.2f} "
                    f"with a {ENTRY_MAX_SLIP_PCT:g}% worse entry and fees.\n{budget}")
        pos = POSITION_MARGIN_USD * lev
        loss = pos * worst
        if loss > h["next_risk"] + 1e-9:
            return (f"{budget}\n⚠️ <b>You're at your limit</b> — skip this one, or wait "
                    f"until an open trade is closed or safe.")
        tgt = trg.get("target")
        win = f", hit the target and you make ~${pos * abs(tgt - price) / price:,.2f}" if tgt else ""
        return (f"💰 <b>Size:</b> <b>${POSITION_MARGIN_USD:,.0f} margin at {lev}x</b> "
                f"(isolated) = a ${pos:,.0f} position in {coin}\n"
                f"    If the stop hits you lose ~${pos * frac:,.2f}, at most ~${loss:,.2f} "
                f"({loss / POSITION_MARGIN_USD * 100:.0f}% of the margin) with a "
                f"{ENTRY_MAX_SLIP_PCT:g}% worse entry and fees{win}.\n{budget}")
    except Exception as exc:                        # noqa: BLE001
        log.debug("sizing line failed: %s", exc)
        return ""


def _management_note(setup_label: str | None = None) -> str:
    """Per-setup trade management from the saved validation (breakouts trail; the
    rest take a fixed target)."""
    m = None
    try:
        from backtesting.crypto_validation import load_validation
        v = load_validation() or {}
        if setup_label:
            m = (v.get("management_by_setup") or {}).get(setup_label)
        if not m and not v.get("management_by_setup"):
            m = (v.get("meta", {}).get("params", {}) or {}).get("management")
        if not m and setup_label:
            from backtesting.crypto_optimize import management_for
            m = management_for(setup_label)
    except Exception:
        m = None
    if not m:
        return "Manage per the Validation page."
    if m.get("note"):
        return m["note"]
    if m.get("trailing"):
        return f"Trail a {m['stop_mult']}×ATR stop, let winners run (hold ≤{m['max_hold']}d)."
    return (f"{m['stop_mult']}×ATR stop, take profit at {m['target_r']}R "
            f"(hold ≤{m['max_hold']}d).")


def _indicators(df: pd.DataFrame) -> dict | None:
    """Live indicator bundle from candles: price, prior close, RSI(2), RSI(14), 20d mean."""
    if len(df) < 25:
        return None
    close = df["close"]
    rsi2 = _rsi_series(close, 2).dropna()
    rsi14 = _rsi_series(close, 14).dropna()
    if len(rsi2) < 2 or len(rsi14) < 1:
        return None
    return {
        "price":     float(close.iloc[-1]),
        "prev":      float(close.iloc[-2]),
        "rsi2_now":  float(rsi2.iloc[-1]),
        "rsi2_prev": float(rsi2.iloc[-2]),
        "rsi14_now": float(rsi14.iloc[-1]),
        "mean20":    float(close.iloc[-20:].mean()),
    }


def _evaluate(trg: dict, ind: dict) -> tuple[str, str]:
    """
    Returns (verdict, reason) where verdict is 'fire' | 'invalidate' | 'wait'.
    Multi-factor confirmation per setup kind; auto-invalidates on a stop hit.
    """
    import json as _json
    cond = _json.loads(trg["condition_json"]) if trg.get("condition_json") else {}
    kind = cond.get("kind")
    price, prev = ind["price"], ind["prev"]
    stop = cond.get("stop")

    if kind == "mr_reversal":
        if stop and price <= stop:
            return ("invalidate", f"stop {_fmt_price(stop)} hit before the bounce")
        lvl = cond.get("rsi2_level", 12.0)
        mean = cond.get("mean")
        turned    = ind["rsi2_prev"] < lvl <= ind["rsi2_now"]      # RSI(2) turning up
        green     = price > prev                                    # price confirming
        below_mean = mean is None or price < mean                   # still in reversion zone
        above_stop = stop is None or price > stop
        if turned and green and below_mean and above_stop:
            return ("fire", f"RSI2 {ind['rsi2_prev']:.0f}→{ind['rsi2_now']:.0f}↑, green bar, "
                            f"below mean {_fmt_price(mean)}")
        return ("wait", "")

    if kind == "mr_reversal_short":
        # Overbought bounce rolls over (SHORT): RSI(2) turns back DOWN through the
        # level + red bar + still above the mean + below the stop. Stop is ABOVE.
        if stop and price >= stop:
            return ("invalidate", f"stop {_fmt_price(stop)} hit before the roll-over")
        lvl = cond.get("rsi2_level", 88.0)
        mean = cond.get("mean")
        turned    = ind["rsi2_prev"] > lvl >= ind["rsi2_now"]      # RSI(2) turning down
        red       = price < prev                                    # price confirming down
        above_mean = mean is None or price > mean                   # still stretched up
        below_stop = stop is None or price < stop
        if turned and red and above_mean and below_stop:
            return ("fire", f"RSI2 {ind['rsi2_prev']:.0f}→{ind['rsi2_now']:.0f}↓, red bar, "
                            f"above mean {_fmt_price(mean)}")
        return ("wait", "")

    if kind == "breakout":
        if stop and price <= stop:
            return ("invalidate", f"stop {_fmt_price(stop)} hit before breakout")
        lvl, rmax = cond.get("level"), cond.get("rsi_max", 80)
        if lvl is not None and price >= lvl and ind["rsi14_now"] < rmax:
            return ("fire", f"broke {_fmt_price(lvl)}, RSI14 {ind['rsi14_now']:.0f} (&lt;{rmax})")
        return ("wait", "")

    if kind == "enter_now_short":
        # skills/new_setups.py: the research entered on the signal close with no
        # extra confirmation, so fire on the first poll unless price has already
        # run more than `max_drift` past the entry or reached the stop/target.
        if stop and price >= stop:
            return ("invalidate", f"stop {_fmt_price(stop)} hit before entry")
        entry, tgt = cond.get("entry"), cond.get("target")
        if tgt is not None and price <= tgt:
            return ("invalidate", f"already at the target {_fmt_price(tgt)}")
        # Drift is measured from the SIGNAL close (the research entry); triggers
        # armed before 28 Oct 2026 have no signal_close and use the arm price.
        # Upper bound only when the scan stored one (re-stopped DS plans); triggers
        # armed before it and DBF keep the old behaviour (no upper bound).
        ref = cond.get("signal_close") or entry
        dn = cond.get("max_drift", 0.03)
        up = cond.get("max_drift_up")
        if ref and price < ref * (1 - dn):
            return ("invalidate", f"moved more than {dn * 100:.0f}% "
                                  f"below the signal price before you could enter")
        if ref and up is not None and price > ref * (1 + up):
            return ("invalidate", f"bounced more than {up * 100:.0f}% above the signal close "
                                  f"({_fmt_price(ref)}) before you could enter")
        atr, k, cap = cond.get("atr"), cond.get("trail_atr"), cond.get("max_stop_pct")
        if atr and k and cap and k * atr / price * 100 > cap:
            return ("invalidate", f"re-anchored stop would be {k * atr / price * 100:.0f}% away "
                                  f"(cap {cap:.0f}%)")
        return ("fire", "research setup on the " + ("4h" if cond.get("timeframe") == "4h" else "daily")
                + " close; enter now")

    if kind == "breakdown":
        if stop and price >= stop:
            return ("invalidate", f"stop {_fmt_price(stop)} hit")
        lvl, rmin = cond.get("level"), cond.get("rsi_min", 20)
        if lvl is not None and price <= lvl and ind["rsi14_now"] > rmin:
            return ("fire", f"broke {_fmt_price(lvl)} down, RSI14 {ind['rsi14_now']:.0f} (&gt;{rmin})")
        return ("wait", "")

    # ── Legacy single-factor fallback (older triggers) ────────────────────────
    ct, cv = trg["condition_type"], trg["condition_value"]
    if ct == "price_below" and price <= cv:
        return ("fire", f"price {_fmt_price(price)} ≤ {_fmt_price(cv)}")
    if ct == "price_above" and price >= cv:
        return ("fire", f"price {_fmt_price(price)} ≥ {_fmt_price(cv)}")
    if ct == "rsi_cross_up" and ind["rsi14_now"] >= cv:
        return ("fire", f"RSI reclaimed {cv:.0f}")
    return ("wait", "")


def _regime_vetoes(trg: dict) -> bool:
    """
    Whether the BTC regime veto hooks (config, both default off) block this fire.
    Longs vetoed while RISK-OFF (BTC_REGIME_VETO); shorts vetoed while RISK-ON
    (SHORT_VETO_IN_RISK_ON). v1 has both off → always returns False.
    """
    import config
    d0 = trg.get("direction") or "long"
    if d0 == "long" and getattr(config, "BTC_200D_LONG_GATE", False):
        try:
            from utils.breadth import long_gate
            ok_, why = long_gate()
            if not ok_:
                log.info("long gate closed: %s", why)
                return True                       # BTC 200d&50d + alt breadth gate
        except Exception:                         # noqa: BLE001 — fail open, log
            log.warning("long gate: unavailable")
    long_veto = getattr(config, "BTC_REGIME_VETO", False)
    short_veto = getattr(config, "SHORT_VETO_IN_RISK_ON", False)
    if not (long_veto or short_veto):
        return False
    try:
        from utils import btc_regime
        label = btc_regime.get_btc_regime()["label"]
    except Exception:                             # noqa: BLE001
        return False
    d = trg.get("direction") or "long"
    if d == "long" and long_veto and label == btc_regime.RISK_OFF:
        return True
    if d == "short" and short_veto and label == btc_regime.RISK_ON:
        return True
    return False


def _cond_of(trg: dict) -> dict:
    try:
        return json.loads(trg.get("condition_json") or "{}")
    except Exception:                               # noqa: BLE001
        return {}


def _fire_plan(trg: dict, price: float) -> dict:
    """Stop (and take profit) re-anchored to the FIRE price for plans whose stop is
    an ATR multiple (Distribution Short: stop = price + 3.5 x signal ATR, TP at 2R),
    so the trade carries the researched risk wherever it is entered. The stop that
    was armed from the signal close is kept in condition_json for the record.
    {} for every other trigger (their stop is a level or set at arm time)."""
    cond = _cond_of(trg)
    if cond.get("kind") != "enter_now_short" or not cond.get("atr") or not cond.get("trail_atr"):
        return {}
    from skills.new_setups import restop
    short = (trg.get("direction") or "short") == "short"
    stop, tp = restop(price, float(cond["atr"]), float(cond["trail_atr"]),
                      cond.get("tp_r"), short)
    if stop is None:
        return {}
    return {"stop": stop, "tp": tp}


def _fired_today_counts(now: datetime.datetime | None = None) -> dict:
    """NEW signals alerted as tradeable today (Sydney day), per direction. Fires
    over the basket cap do not count (they were paper only)."""
    from guard.ledger import sydney_day
    from triggers.outcomes import is_basket_capped
    today = sydney_day(now)
    from config import DS4_LABEL
    out = {"long": 0, "short": 0, "ds4": 0}
    for t in tdb.get_fired_trades():
        fa = t.get("fired_at")
        if not fa or is_basket_capped(t):
            continue
        try:     # any ISO form (Postgres trims microsecond zeros: .12345+00:00)
            ts = pd.Timestamp(str(fa)).to_pydatetime()
        except (ValueError, TypeError):
            continue
        if sydney_day(ts) != today:
            continue
        d = t.get("direction") or "long"
        out[d] = out.get(d, 0) + 1
        if t.get("setup_label") == DS4_LABEL:
            out["ds4"] += 1
    return out


def _basket_cap_text(trg: dict, price: float, n_today: int, cap: int) -> str:
    coin = trg["symbol"].replace("-USD", "")
    d = trg.get("direction") or "long"
    word = "short" if d == "short" else "long"
    return (f"⏸ <b>{coin} {word}: not a trade today (basket cap)</b>\n"
            f"<i>{trg.get('setup_label') or 'setup'}</i> fired at {_fmt_price(price)}, but "
            f"{n_today} new {word} signals have already been sent today (Sydney day). "
            f"Your cap is {cap} per direction per day, because same-direction alts move "
            f"together and a 4th or 5th one is the same bet again.\n"
            "It is tracked as a paper trade only (labelled \"basket cap\"). "
            "Do not place it. Nothing to do.")


def poll_once(track: bool = True, only_ids: set | None = None) -> dict:
    """One evaluation pass over all active triggers. Returns a summary.
    `only_ids`: evaluate just these triggers (the DS4 fire pass before a trade message,
    triggers/autoscan._ds4_before_message); `track=False` skips outcome tracking."""
    now_iso = datetime.datetime.utcnow().isoformat()
    tdb.expire_stale(now_iso)

    # Follow already-fired signals to their exit (live track record). Isolated so
    # a tracking hiccup never blocks new alerts.
    track_res = {}
    if track:
        try:
            from triggers import outcomes
            track_res = outcomes.update_open_trades()
        except Exception as exc:                       # noqa: BLE001
            log.warning("outcome tracking failed — %s", exc)
    track = track_res

    active = tdb.get_triggers("active")
    if only_ids is not None:
        active = [t for t in active if t["id"] in only_ids]
    if not active:
        return {"active": 0, "fired": 0, "invalidated": 0, **track}

    symbols = sorted({t["symbol"] for t in active})
    # The trading venue first (Bybit perps — prices match what you trade), then
    # the usual venue chain for anything it did not return.
    from config import CANDLE_VENUE
    candles = exchange.get_ohlcv_batch(symbols, timeframe="1d", limit=_CANDLE_LIMIT,
                                       exchange=CANDLE_VENUE)
    # Coins of the venue's perp universe never fall back to another venue's
    # same-ticker SPOT pair (can be a different asset); older triggers still can.
    missing = [s_ for s_ in symbols if s_ not in candles
               and not exchange.in_perp_universe(s_, CANDLE_VENUE)]
    if missing:
        candles.update(exchange.get_ohlcv_batch(missing, timeframe="1d", limit=_CANDLE_LIMIT))

    fired = invalidated = capped_n = 0
    fire_counts = None          # per-direction tradeable fires today, loaded on first fire
    for t in active:
        df = candles.get(t["symbol"])
        if df is None:
            continue
        ind = _indicators(df)
        if ind is None:
            continue
        verdict, reason = _evaluate(t, ind)
        if verdict == "fire" and _regime_vetoes(t):
            # Veto hooks (both default off): skip firing in the adverse regime.
            log.info("VETOED #%d %s — BTC regime veto (%s)", t["id"], t["symbol"],
                     t.get("direction"))
            continue
        if verdict == "fire" and (t.get("direction") or "long") == "long":
            # Do-not-chase guard: never send a long into a coin that is already
            # stretched far above its averages (the ORCA/OGN liquidation pattern).
            try:
                from utils import overext
                mx = overext.measure(t["symbol"])
            except Exception as exc:               # noqa: BLE001 — guard must not block alerts
                log.debug("overext guard failed: %s", exc)
                mx = None
            if mx and mx["overextended"]:
                telegram.send_message(overext.chase_message(t["symbol"], mx, t.get("setup_label", "")))
                tdb.set_status(t["id"], "too_extended")
                log.info("BLOCKED #%d %s — too extended (%.1f ATR above 4h EMA20)",
                         t["id"], t["symbol"], mx["ext_4h"])
                continue
        if verdict == "fire":
            price = ind["price"]
            d = t.get("direction") or "long"
            # Re-anchor ATR-multiple stops (Distribution Short) to the fire price.
            fp = _fire_plan(t, price)
            t_fire = {**t, **{k: v for k, v in fp.items() if v is not None}}
            cond = _cond_of(t)
            if fp:
                cond.update({"stop_armed": t.get("stop"), "stop": fp["stop"],
                             "tp": fp.get("tp"), "restop_at_fire": True})
            # Basket risk guard: at most FIRE_CAP_PER_DIR_PER_DAY new tradeable
            # alerts per Sydney day per direction (all setups). Extra fires are
            # tracked as paper, labelled "basket cap", and not sent as a trade.
            from config import FIRE_CAP_PER_DIR_PER_DAY as _cap
            if fire_counts is None:
                try:
                    fire_counts = _fired_today_counts()
                except Exception as exc:                  # noqa: BLE001 — fail open
                    log.warning("basket cap count failed — %s", exc)
                    fire_counts = {}
            capped = bool(_cap) and fire_counts.get(d, 0) >= _cap
            # Daily Distribution Short keeps priority: DS4 fires earlier in the Sydney
            # day and may use at most DS4_MAX_SHORTS_PER_DAY of the short slots.
            from config import DS4_LABEL, DS4_MAX_SHORTS_PER_DAY as _ds4cap
            is_ds4 = t.get("setup_label") == DS4_LABEL
            if is_ds4 and _ds4cap is not None and fire_counts.get("ds4", 0) >= _ds4cap:
                capped = True
            if capped:
                cond["basket_cap"] = True
                text = _basket_cap_text(t_fire, price, fire_counts.get(d, 0), _cap)
            else:
                text = _alert_text(t_fire, price, reason)
            snap = None
            try:                           # positioning features: logged, never blocking
                from features.snapshot import snapshot, alert_line
                snap = snapshot(t["symbol"].replace("-USD", "USDT"), t.get("direction"))
                line = alert_line(snap)
                if line and not capped:
                    text += f"\n📡 {line}"
            except Exception as exc:                      # noqa: BLE001
                log.debug("feature snapshot failed: %s", exc)
            # Forward-test flags (docs/edge_fix/shorts.md section 4): logged on the
            # row, never gating. Liquidity + BTC 50d come from the scan, OI from OKX.
            fwd = _fwd_flags(t, cond)
            cond["fwd"] = fwd
            if snap is not None:
                snap.update({f"fwd_{k}": v for k, v in fwd.items()})
            from config import QUIET_FIRE
            from trade_digest import DIGEST_SETUPS
            quiet = QUIET_FIRE and t.get("setup_label") in DIGEST_SETUPS
            if quiet:
                cond["quiet"] = True       # delivered by the next trade message (7am, 3:30pm or 7pm)
            # Quiet: tracked now, delivered in the next trade message (trade_digest.py).
            delivered = True if quiet else telegram.send_message(text)
            # Mark fired if delivered (or Telegram is a no-op); leave active to
            # retry on a transient send failure so a real alert isn't lost.
            if delivered or not telegram.is_configured():
                extra = {"condition_json": json.dumps(cond, default=str)}
                if fp:
                    extra["stop"] = fp["stop"]
                    if fp.get("tp") is not None:
                        extra["tp"] = fp["tp"]
                tdb.mark_fired(t["id"], price,
                               note=(f"basket cap: {reason}" if capped else reason), extra=extra)
                fired += 1
                if capped:
                    capped_n += 1
                else:
                    fire_counts[d] = fire_counts.get(d, 0) + 1
                    if is_ds4:
                        fire_counts["ds4"] = fire_counts.get("ds4", 0) + 1
                try:                       # desk: background review, replies in ~1 to 2 min
                    from config import DESK_AUTO_ON_ALERT
                    if not capped and DESK_AUTO_ON_ALERT:
                        from desk.agents.service import review_trigger_async
                        review_trigger_async(t_fire, price)
                except Exception as exc:                  # noqa: BLE001
                    log.debug("desk queue failed: %s", exc)
                if snap:
                    try:                   # stored in app_state: no schema change needed
                        from features.snapshot import to_json
                        tdb.set_state(f"features:{t['id']}", to_json(snap))
                    except Exception as exc:              # noqa: BLE001
                        log.debug("feature store failed: %s", exc)
                try:                       # guard: this alert is "issued", not revenge
                    from guard.ledger import Ledger
                    from config import POSITION_MARGIN_USD
                    if t.get("direction") in ("long", "short") and not capped:
                        # alert sent ≠ trade taken: the 1R lock is only used up on /took
                        Ledger().issue({"symbol": t["symbol"], "type": "plain",
                                        "direction": t["direction"],
                                        "entry": price, "stop": t_fire.get("stop"),
                                        "margin": POSITION_MARGIN_USD, "trigger_id": t["id"]},
                                       consume_lock=False)
                except Exception as exc:                  # noqa: BLE001
                    log.debug("guard issue failed: %s", exc)
                log.info("FIRED #%d %s — %s%s", t["id"], t["symbol"], reason,
                         " (basket cap: paper only)" if capped else "")
            else:
                log.warning("trigger #%d met but Telegram send failed; will retry", t["id"])
        elif verdict == "invalidate":
            tdb.set_status(t["id"], "invalidated")
            invalidated += 1
            log.info("INVALIDATED #%d %s — %s", t["id"], t["symbol"], reason)

    return {"active": len(active), "fired": fired, "invalidated": invalidated,
            "basket_capped": capped_n, **track}


def _fwd_flags(trg: dict, cond: dict) -> dict:
    """Post hoc forward-test flags for a fired signal (logged only): liquidity
    (20d turnover >= $5M and listed >= 180d) and BTC below its 50d from the scan
    that armed it, OI (coin units) change over 72h from OKX at fire time."""
    out = dict(cond.get("fwd") or {})
    try:
        from features.derivs import oi_change_okx
        oi = oi_change_okx(trg["symbol"], 72)
    except Exception:                               # noqa: BLE001
        oi = None
    out["oi_chg_72h"] = oi
    out["oi_3d_rising"] = None if oi is None else bool(oi > 0)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="QuantCore trigger monitor")
    ap.add_argument("--interval", type=int, default=180, help="poll seconds (min 60)")
    ap.add_argument("--once", action="store_true", help="single pass then exit")
    ap.add_argument("--heartbeat-telegram-hours", type=float, default=0.0,
                    help="send a 'still alive' Telegram every N hours (0 = off)")
    ap.add_argument("--max-minutes", type=float, default=0.0,
                    help="exit cleanly after N minutes (0 = run forever); lets a "
                         "CI job poll on a loop and hand over to the next run")
    ap.add_argument("--quiet-start", action="store_true",
                    help="don't send the 'Monitor started' Telegram (relay runs)")
    args = ap.parse_args()
    interval = max(args.interval, _MIN_INTERVAL)

    tdb.init_db()
    if not telegram.is_configured():
        log.warning("Telegram not configured — alerts will be logged only. "
                    "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env.")

    if args.once:
        log.info("monitor: single pass — %s", poll_once())
        return

    n_active = len(tdb.get_triggers("active"))
    log.info("monitor: starting, poll every %ds, %d active triggers. Ctrl-C to stop.",
             interval, n_active)
    if not args.quiet_start:
        telegram.send_message(f"🟢 <b>Monitor started</b> — watching {n_active} armed "
                              f"trigger(s), polling every {interval}s.")
    deadline = time.time() + args.max_minutes * 60 if args.max_minutes else None
    hb_secs = args.heartbeat_telegram_hours * 3600
    last_hb = time.time()
    try:
        while True:
            # Scheduled Scan & Arm (6:50am / daily close / 3pm) — before the poll
            # so newly armed triggers are evaluated straight away.
            try:
                from triggers import autoscan
                autoscan.run_due()
            except Exception as exc:                # noqa: BLE001 — never kill the loop
                log.error("autoscan error: %s", exc)
            try:                                    # Bybit account alerts, same chat
                from utils import bybit_eye
                bybit_eye.run()
            except Exception as exc:                # noqa: BLE001 (never kill the loop)
                log.warning("bybit alerts error: %s", exc)
            try:
                s = poll_once()
                # Heartbeat: ONE line every poll, so a quiet loop is distinguishable
                # from a dead one (this is what "nothing is watching" rules out).
                log.info("poll %s UTC · %d active · %d fired · %d invalidated",
                         datetime.datetime.utcnow().strftime("%H:%M:%S"),
                         s["active"], s["fired"], s["invalidated"])
                if hb_secs and time.time() - last_hb >= hb_secs:
                    telegram.send_message(f"💓 <b>Monitor alive</b> — {s['active']} "
                                          f"active trigger(s), still watching.")
                    last_hb = time.time()
            except Exception as exc:                # noqa: BLE001 — keep the loop alive
                log.error("poll error: %s", exc)
            # Wake early for a scheduled scan so it runs on time, not up to 15 min late.
            nap = interval
            try:
                from triggers import autoscan
                nap = min(interval, autoscan.seconds_to_next() + 5)
            except Exception:                       # noqa: BLE001
                pass
            if deadline and time.time() + nap > deadline:
                log.info("monitor: max runtime reached — exiting for hand-over.")
                return
            # Wait for the next poll while answering Telegram commands.
            try:
                from utils import tg_commands
                tg_commands.listen(max(nap, _MIN_INTERVAL))
            except Exception as exc:                # noqa: BLE001
                log.warning("command listener failed: %s", exc)
                time.sleep(max(nap, _MIN_INTERVAL))
    except KeyboardInterrupt:
        log.info("monitor: stopped.")


if __name__ == "__main__":
    main()
