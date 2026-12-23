"""Always on: trade signals in every BTC regime (23 Dec 2026). PRE-REGISTERED.

Problem: no signal for 19 days (4 to 23 Dec). Distribution Short is blocked when BTC is
DOWN and Downtrend Bounce Fade only runs when BTC is MIXED, so a bear market switches
the whole system off. Question: which variants keep an edge in the regimes the live
rules skip, and together give a signal every couple of days?

Variants (fixed before running; nothing tuned after):
  DS      Distribution Short, live rules, but ANY BTC regime. Daily bars.
  DBF     Downtrend Bounce Fade, live rules, ANY BTC regime. Daily bars.
  DS4     Distribution Short rules on 4h bars (same bar counts), any regime.
  AL      Accumulation Long, exact mirror of DS: dumped hard (120 bar return <= -50% or
          50 SMA below 200 SMA), first quiet bar (BB width bottom 10% of 180 bars), close
          in the UPPER half of the 20 bar range. Long, stop 3.5 ATR below, 3.5 ATR trail,
          TP 2R. Daily bars.
  AL4     AL on 4h bars.
Exits: DS/AL live rules (3.5 ATR trail, TP 2R, 60 days daily / 10 days 4h).
       DBF live rules (stop 0.25 ATR over the 7 bar high, target 20 EMA, 10 days).
Entry: the first trade message slot after the signal bar closes (7am, 3:30pm, 7pm
Sydney = 1h bars closing 20:00, 05:00, 08:00 UTC), at that bar's close.
Costs: taker 0.36% round trip + real funding. R = (net - cost) / stop%.
Periods: IS 2023-01 .. 2025-07, OOS 2025-07 .. data end. Results split by the BTC regime
on the signal day (UP / MIXED / DOWN, live btc_trend).
Baseline: same direction and exits on random eligible bars, 1 per signal, per coin.
PASS (per variant x regime, decided now): OOS n >= 30, OOS PF >= 1.3, OOS t >= 2.0,
IS PF >= 1.1, and OOS PF at least 0.2 above the random baseline's OOS PF.
"""
import os, sys
from multiprocessing import Pool
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research" / "my_edge"))
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DEAD_BEFORE", "2026-12-15")
import core as C
from skills import new_setups as NS

NAN = float("nan")
COST = C.COSTS["taker"]
SLOT_BARS = {19, 4, 7}                       # 1h bar open hours whose close is a slot
BTC_D = None
BTC_LAB = None


def init():
    global BTC_D, BTC_LAB
    BTC_D = C.load("BTCUSDT")["close"].resample("1D").last()
    BTC_LAB = NS.btc_trend(BTC_D)


def per(t):
    return "IS" if C.IS_START <= t < C.IS_END else ("OOS" if t >= C.IS_END else None)


def bars(k, rule):
    d = k[["open", "high", "low", "close", "volume"]].resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    n = 24 if rule == "1D" else 4
    return d[k["close"].resample(rule, label="left", closed="left").count() == n]


def signals(d, rule):
    """dict name -> (mask, side, stop, tp_r, trail_frac, target) on bar frame d (any regime)."""
    x = NS._ind(d)
    out = {}
    # DS (live, minus the BTC filter)
    post_up = (x["ret120"] >= 0.50) | (x["sma50"] > x["sma200"])
    coiled = (x["bbw_pct"] <= 0.10) & post_up
    first = coiled & ~coiled.shift(fill_value=False)
    mid = (x["hh20p"] + x["ll20p"]) / 2
    liq = x["qvol20"] >= NS.DIST_MIN_QV
    ds = (first & (x["c"] < mid) & liq & x["sma200"].notna()).fillna(False)
    out["DS" if rule == "1D" else "DS4"] = (ds, -1, x["c"] + 3.5 * x["atr"], 2.0, 3.5 * x["atr"] / x["c"], None)
    # AL mirror
    post_dn = (x["ret120"] <= -0.50) | (x["sma50"] < x["sma200"])
    coiled_d = (x["bbw_pct"] <= 0.10) & post_dn
    first_d = coiled_d & ~coiled_d.shift(fill_value=False)
    al = (first_d & (x["c"] > mid) & liq & x["sma200"].notna()).fillna(False)
    out["AL" if rule == "1D" else "AL4"] = (al, 1, x["c"] - 3.5 * x["atr"], 2.0, 3.5 * x["atr"] / x["c"], None)
    if rule == "1D":
        rip = x["z5"].rolling(7).max() >= 2.0
        peak = ((x["h"] - x["ema20"]) / x["atr"]).rolling(7).max() >= 2.5
        calm = x["tr3"] <= x["atr"]
        room = (x["c"] - x["ema20"]) >= 0.25 * x["atr"]
        fade = (rip & peak & calm & room & (x["c"] < x["sma200"]) & (x["qvol20"] >= NS.FADE_MIN_QV)).fillna(False)
        out["DBF"] = (fade & ~ds, -1, x["h"].rolling(7).max() + 0.25 * x["atr"], NAN, NAN, x["ema20"])
    return out


def run(sym):
    k = C.load(sym)
    if k is None or len(k) < 24 * 260:
        return []
    o, h, l, c, fu = (k[x].to_numpy() for x in ("open", "high", "low", "close", "fund"))
    dead = bool(k["dead"].iloc[0])
    hours = k.index.hour.to_numpy()
    rng = np.random.default_rng(abs(hash(sym)) % 2**32)
    rows = []
    for rule in ("1D", "4h"):
        d = bars(k, rule)
        if len(d) < 205:
            continue
        step = pd.Timedelta(days=1) if rule == "1D" else pd.Timedelta(hours=4)
        maxb = 60 * 24 if rule == "1D" else 10 * 24
        for name, (mask, side, stop, tpr, trail, target) in signals(d, rule).items():
            m = mask.to_numpy()
            st_a, tr_a = stop.to_numpy(), (trail.to_numpy() if hasattr(trail, "to_numpy") else None)
            tg_a = target.to_numpy() if target is not None else None
            sig = np.flatnonzero(m)
            elig = np.flatnonzero(np.isfinite(st_a))
            rnd = rng.choice(elig, size=min(len(sig), len(elig)), replace=False) if len(sig) and len(elig) else []
            for kind, idxs in (("sig", sig), ("rand", rnd)):
                busy = -1
                for di in sorted(idxs):
                    t_close = d.index[di] + step
                    p = per(t_close)
                    if p is None:
                        continue
                    try:
                        i = k.index.get_loc(t_close - pd.Timedelta(hours=1))
                    except KeyError:
                        continue
                    i0 = i
                    while i0 < len(c) - 2 and hours[i0] not in SLOT_BARS:   # next message slot
                        i0 += 1
                    if i0 <= busy or i0 >= len(c) - 2 or not np.isfinite(c[i0]):
                        continue
                    e, st = c[i0], st_a[di]
                    if not np.isfinite(st) or (st - e) * side >= 0:
                        continue
                    sp = abs(st - e) / e
                    if sp < 0.01 or sp > 0.6:
                        continue
                    if tg_a is not None:          # DBF price target -> R target
                        tg = tg_a[di]
                        if not np.isfinite(tg) or (tg - e) * side <= 0:
                            continue
                        tr_, tpr_ = NAN, abs(tg - e) / abs(st - e)
                    else:
                        tr_, tpr_ = tr_a[di], tpr
                    j, net, sp2, code, _ = C.sim(o, h, l, c, fu, int(i0), side, float(st), 0.0,
                                                 float(tr_), float(tpr_), maxb if tg_a is None else 10 * 24, 0.0, dead)
                    if code == 5:
                        continue
                    busy = j
                    day = t_close.normalize() - pd.Timedelta(days=1)
                    reg = BTC_LAB.get(day, "NA") if BTC_LAB is not None else "NA"
                    rows.append((sym, name, kind, k.index[i0], p, reg, (net - COST) / sp2, sp2))
    return rows


if __name__ == "__main__":
    syms = C.universe_symbols()
    print(len(syms), "symbols", flush=True)
    with Pool(2, initializer=init) as pool:
        rows = [r for part in pool.imap_unordered(run, syms, chunksize=4) for r in part]
    df = pd.DataFrame(rows, columns=["sym", "var", "kind", "t", "per", "reg", "R", "stop_pct"])
    out = Path(__file__).resolve().parent
    df.to_parquet(out / "trades.parquet")
    res = []
    for (v, kind, p, reg), g in df.groupby(["var", "kind", "per", "reg"]):
        r = g.R
        w, lo = r[r > 0].sum(), -r[r < 0].sum()
        res.append(dict(var=v, kind=kind, per=p, reg=reg, n=len(r), pf=round(w / lo, 2) if lo else np.inf,
                        avgR=round(r.mean(), 3), win=round((r > 0).mean(), 2),
                        t=round(r.mean() / r.std() * np.sqrt(len(r)), 2) if len(r) > 1 else np.nan))
    t = pd.DataFrame(res)
    t.to_csv(out / "summary.csv", index=False)
    pd.set_option("display.width", 200, "display.max_rows", 200)
    print(t[t.kind == "sig"].to_string(index=False))
