"""
Two SHORT setups that passed the Oct 2026 research (research/families/REPORT*.md):

  Distribution Short     A coin that ran up hard (+50% in 120 days, or 50 SMA above
                         200 SMA) goes quiet (Bollinger width in the bottom 10% of
                         180 days) and slips into the lower half of its 20-day range.
                         Short the FIRST quiet day. Not when BTC is trending down.
                         Stop 3.5 ATR above, trail 3.5 ATR, take profit at
                         2R (docs/edge_fix/shorts.md V5), up to 60 days.
                         Full MEXC perp universe: n 669, PF 2.24, +0.366R.

  Downtrend Bounce Fade  A coin BELOW its 200 SMA bounces sharply (5-day return
                         z-score >= 2 within the last 7 days, peak >= 2.5 ATR above
                         the 20 EMA), the last 3 days are calmer (avg true range
                         <= ATR) and price is still >= 0.25 ATR above the 20 EMA.
                         Only when BTC is MIXED and the coin trades >= $2M a day.
                         Stop 0.25 ATR above the 7-day high, target the 20 EMA,
                         up to 10 days. Liquid coins: n 415, PF 1.63, +0.099R.

Vectorised over a whole daily DataFrame so the backtest and the live scan use the
exact same code. Only data up to and including each bar is used.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DIST = "Distribution Short"
FADE = "Downtrend Bounce Fade"
# Distribution Short on complete 4h candles, BTC daily trend UP only (research/always_on,
# pre-registered 23 Dec 2026: BTC UP out of sample n 616, PF 1.34 vs random 1.00, t 2.87).
DIST4 = "Distribution Short 4h"
LABELS = {DIST, FADE, DIST4}

DESCRIPTIONS = {
    DIST: ("Ran up hard, has gone quiet (volatility in the bottom 10% of 6 months) and is "
           "slipping to the bottom of its range. Supply is absorbing demand; the next "
           "expansion tends to be down. Short, trail the stop."),
    DIST4: ("Ran up hard, has gone quiet on the 4 hour chart and is slipping to the bottom "
            "of its recent range while Bitcoin is in an uptrend. Short, trail the stop, "
            "close within 10 days."),
    FADE: ("A sharp bounce in a coin that is below its 200-day trend, now losing steam. "
           "Relief rallies like this are mostly short covering. Short, take profit at the "
           "20 EMA (usually within ~4 days)."),
}

DIST_MIN_QV = 0.5e6
# docs/edge_fix/shorts.md V5: take profit at 2R while trailing. Selected in sample
# (+0.047R, p 0.04), out of sample n 292, PF 2.36, +0.427R, both halves positive.
DIST_TP_R = 2.0
FADE_MIN_QV = 2e6
# Live candles come from MEXC, whose volume runs a median 13.4x below the Binance
# volume these floors were researched on. triggers/scan sets this from config so
# the live universe matches the research (docs/edge_fix/trade_flow.md (e)).
QV_SOURCE_FACTOR = 1.0


def btc_trend(btc_close: pd.Series) -> pd.Series:
    """UP / MIXED / DOWN per day from BTC's close vs its 50 and 200 SMA."""
    c = btc_close
    s50, s200 = c.rolling(50).mean(), c.rolling(200).mean()
    lab = pd.Series("MIXED", index=c.index)
    lab[(c > s200) & (s50 > s200) & (c > s50)] = "UP"
    lab[(c < s200) & (s50 < s200) & (c < s50)] = "DOWN"
    lab[s200.isna()] = "NA"
    return lab


def _ind(df: pd.DataFrame) -> pd.DataFrame:
    c, h, l = df["close"], df["high"], df["low"]
    v = df["volume"] if "volume" in df.columns else pd.Series(np.nan, index=df.index)
    x = pd.DataFrame(index=df.index)
    x["c"], x["h"], x["l"] = c, h, l
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    x["atr"] = tr.rolling(14).mean()
    x["tr3"] = tr.rolling(3).mean()
    x["ema9"] = c.ewm(span=9, adjust=False).mean()
    x["ema20"] = c.ewm(span=20, adjust=False).mean()
    x["sma50"] = c.rolling(50).mean()
    x["sma200"] = c.rolling(200).mean()
    r5 = c / c.shift(5) - 1
    x["z5"] = (r5 - r5.rolling(90).mean()) / r5.rolling(90).std()
    x["ret120"] = c / c.shift(120) - 1
    std20 = c.rolling(20).std()
    x["bbw_pct"] = (4 * std20 / c.rolling(20).mean()).rolling(180).rank(pct=True)
    x["hh20p"] = h.rolling(20).max().shift(1)
    x["ll20p"] = l.rolling(20).min().shift(1)
    x["qvol20"] = (c * v).rolling(20).mean()
    return x


def detect(df: pd.DataFrame, btc_close: pd.Series | None) -> pd.DataFrame:
    """Per bar: label (or None) and the trade plan. Columns: label, stop, target,
    trail_atr, max_hold, atr."""
    x = _ind(df)
    out = pd.DataFrame(index=df.index, data={"label": None, "stop": np.nan, "target": np.nan,
                                              "trail_atr": np.nan, "max_hold": np.nan,
                                              "tp_r": np.nan})
    out["atr"] = x["atr"]
    if btc_close is None or len(x) < 205:
        return out
    btc = btc_trend(btc_close.reindex(x.index.normalize(), method="ffill"))
    btc.index = x.index

    # ── Distribution Short ──
    post_up = (x["ret120"] >= 0.50) | (x["sma50"] > x["sma200"])
    coiled = (x["bbw_pct"] <= 0.10) & post_up
    first = coiled & ~coiled.shift(fill_value=False)
    lower_half = x["c"] < (x["hh20p"] + x["ll20p"]) / 2
    dist = first & lower_half & (btc != "DOWN") & (btc != "NA") & (x["qvol20"] >= DIST_MIN_QV / QV_SOURCE_FACTOR)

    # ── Downtrend Bounce Fade ──
    rip = x["z5"].rolling(7).max() >= 2.0
    peak = ((x["h"] - x["ema20"]) / x["atr"]).rolling(7).max() >= 2.5
    calm = x["tr3"] <= x["atr"]
    room = (x["c"] - x["ema20"]) >= 0.25 * x["atr"]
    fade = (rip & peak & calm & room & (x["c"] < x["sma200"]) & (btc == "MIXED")
            & (x["qvol20"] >= FADE_MIN_QV / QV_SOURCE_FACTOR))

    hi7 = x["h"].rolling(7).max()
    d = dist.fillna(False).values
    f = fade.fillna(False).values
    out.loc[d, "label"] = DIST
    out.loc[d, "stop"] = (x["c"] + 3.5 * x["atr"])[d]
    out.loc[d, "trail_atr"] = 3.5
    out.loc[d, "max_hold"] = 60
    out.loc[d, "tp_r"] = DIST_TP_R
    ff = f & ~d                                       # one label per bar
    out.loc[ff, "label"] = FADE
    out.loc[ff, "stop"] = (hi7 + 0.25 * x["atr"])[ff]
    out.loc[ff, "target"] = x["ema20"][ff]
    out.loc[ff, "max_hold"] = 10
    return out


def latest(df: pd.DataFrame, btc_close: pd.Series | None) -> dict | None:
    """The setup on the last CLOSED daily bar of df (the live scan), or None.
    Exchanges return today's still-forming candle as the last row; the research
    only ever used closed bars, so it is dropped here."""
    if df is None or len(df) < 206:
        return None
    today = pd.Timestamp.utcnow().tz_localize(None).normalize()
    if pd.Timestamp(df.index[-1]).normalize() >= today:
        df = df.iloc[:-1]
    row = detect(df, btc_close).iloc[-1]
    if not row["label"]:
        return None
    return {"label": row["label"], "stop": float(row["stop"]),
            "target": None if pd.isna(row["target"]) else float(row["target"]),
            "trail_atr": None if pd.isna(row["trail_atr"]) else float(row["trail_atr"]),
            "max_hold": int(row["max_hold"]), "atr": float(row["atr"]),
            "tp_r": None if pd.isna(row["tp_r"]) else float(row["tp_r"]),
            "close": float(df["close"].iloc[-1])}


# ── Distribution Short 4h (DS4) ──────────────────────────────────────────────
BAR_4H = pd.Timedelta(hours=4)
DIST4_TRAIL_ATR = 3.5
DIST4_TP_R = 2.0
DIST4_MAX_HOLD_DAYS = 10


def _utc_naive(ts=None) -> pd.Timestamp:
    t = pd.Timestamp(ts) if ts is not None else pd.Timestamp.now("UTC")
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t


def closed_4h(df: pd.DataFrame, now=None) -> pd.DataFrame:
    """Only COMPLETE 4h candles (index = bar open, UTC): a bar is kept once
    open + 4h <= now. Exchanges return the forming candle last; it is dropped."""
    if df is None or len(df) == 0:
        return df
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    return df[(idx + BAR_4H) <= _utc_naive(now)]


def btc_regime_4h(btc_daily_close: pd.Series | None, index) -> pd.Series:
    """BTC daily trend (btc_trend) for each 4h bar, taken from the last DAILY bar that
    closed before the 4h bar closed (research/always_on: day = close.normalize() - 1 day).
    A missing day reads "NA", which never trades (fail closed)."""
    index = pd.DatetimeIndex(index)
    if btc_daily_close is None or len(btc_daily_close) == 0:
        return pd.Series("NA", index=index)
    b = btc_daily_close.copy()
    bi = pd.DatetimeIndex(b.index)
    if bi.tz is not None:
        bi = bi.tz_convert("UTC").tz_localize(None)
    b.index = bi.normalize()
    b = b[~b.index.duplicated(keep="last")].sort_index()
    lab = btc_trend(b)
    day = (index + BAR_4H).normalize() - pd.Timedelta(days=1)
    return pd.Series(lab.reindex(day).to_numpy(), index=index).fillna("NA")


def detect_4h(df: pd.DataFrame, btc_daily_close: pd.Series | None,
              qv_factor: float | None = None) -> pd.DataFrame:
    """The exact Distribution Short rules on 4h bars (same bar counts: 120 x 4h return,
    50/200 x 4h SMAs, Bollinger width rank over 180 x 4h, 20 x 4h range), FIRST quiet
    bar only, and only while BTC's daily trend is UP (it lost in MIXED and DOWN).
    Pass complete bars only (closed_4h). Columns as detect()."""
    x = _ind(df)
    out = pd.DataFrame(index=df.index, data={"label": None, "stop": np.nan, "target": np.nan,
                                              "trail_atr": np.nan, "max_hold": np.nan,
                                              "tp_r": np.nan})
    out["atr"] = x["atr"]
    if btc_daily_close is None or len(x) < 205:
        return out
    qf = float(qv_factor) if qv_factor else float(QV_SOURCE_FACTOR or 1.0)
    reg = btc_regime_4h(btc_daily_close, x.index)
    post_up = (x["ret120"] >= 0.50) | (x["sma50"] > x["sma200"])
    coiled = (x["bbw_pct"] <= 0.10) & post_up
    first = coiled & ~coiled.shift(fill_value=False)
    lower_half = x["c"] < (x["hh20p"] + x["ll20p"]) / 2
    ds = (first & lower_half & (reg == "UP") & (x["qvol20"] >= DIST_MIN_QV / qf)
          & x["sma200"].notna()).fillna(False).to_numpy(dtype=bool)
    out.loc[ds, "label"] = DIST4
    out.loc[ds, "stop"] = (x["c"] + DIST4_TRAIL_ATR * x["atr"])[ds]
    out.loc[ds, "trail_atr"] = DIST4_TRAIL_ATR
    out.loc[ds, "max_hold"] = DIST4_MAX_HOLD_DAYS
    out.loc[ds, "tp_r"] = DIST4_TP_R
    return out


def latest_4h(df: pd.DataFrame, btc_daily_close: pd.Series | None, now=None,
              qv_factor: float | None = None) -> dict | None:
    """DS4 on the most recent COMPLETE 4h bar, or None. The bar must be the one that
    closed at the last 4h boundary before `now` (a coin with stale candles is skipped)."""
    if df is None or len(df) == 0:
        return None
    now = _utc_naive(now)
    d = closed_4h(df, now)
    if d is None or len(d) < 206:
        return None
    last_open = _utc_naive(d.index[-1])
    if last_open + BAR_4H != now.floor("4h"):
        return None                               # not the bar that just closed
    row = detect_4h(d, btc_daily_close, qv_factor).iloc[-1]
    if row["label"] != DIST4:
        return None
    return {"label": DIST4, "stop": float(row["stop"]), "target": None,
            "trail_atr": DIST4_TRAIL_ATR, "max_hold": DIST4_MAX_HOLD_DAYS,
            "atr": float(row["atr"]), "tp_r": DIST4_TP_R,
            "close": float(d["close"].iloc[-1]), "bar_open": last_open.isoformat()}


def restop(entry: float, atr: float | None, trail_atr: float | None,
           tp_r: float | None = None, short: bool = True) -> tuple[float | None, float | None]:
    """Stop and take profit for an entry at `entry`, keeping the research's ATR
    multiple (stop = entry + trail_atr x ATR for a short) instead of the level
    fixed from the signal close. Returns (stop, tp); (None, None) when the plan
    has no ATR multiple (e.g. Downtrend Bounce Fade, whose stop is a price level)."""
    import math
    try:
        entry, atr, trail_atr = float(entry), float(atr), float(trail_atr)
    except (TypeError, ValueError):
        return None, None
    # NaN/inf must never reach a stop (Supabase rejects NaN JSON after the alert
    # was sent, so the trigger would re-fire every poll).
    if not all(math.isfinite(v) and v > 0 for v in (entry, atr, trail_atr)):
        return None, None
    sg = 1 if short else -1
    stop = entry + sg * trail_atr * atr
    tp = entry - sg * tp_r * abs(stop - entry) if tp_r else None
    return stop, tp
