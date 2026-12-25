"""24 Dec 2026: movers ranked by the true rolling 24h change, not MEXC's day % (resets 16:00 UTC)."""
import numpy as np, pandas as pd
from desk import movers


def _df(start, end, n=120):
    c = np.linspace(start, end, n)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1.0})


def test_pct_24h_uses_the_close_24_bars_back():
    df = _df(100, 100, 120)
    df.loc[95:, "close"] = 100.0
    df.loc[119, "close"] = 106.2
    assert abs(movers.pct_24h(df) - 6.2) < 1e-9
    assert movers.pct_24h(df.iloc[:20]) is None


def test_live_pool_takes_wide_ranges_even_when_mexc_day_pct_is_flat():
    t = {f"C{i}/USDT:USDT": {"last": 100, "high": 100 + i, "low": 100, "quoteVolume": 5e6,
                             "percentage": 0.1} for i in range(1, 60)}
    t["BTC/USDT:USDT"] = {"last": 49726, "high": 49974, "low": 46733, "quoteVolume": 9e9, "percentage": 0.7}
    pool = dict(movers.live_pool(5, tickers=t))
    assert "C59" in pool and "BTC" in pool and len(pool) <= 25    # widest ranges + MEXC top, bounded


def test_board_ranks_by_rolling_change(monkeypatch):
    frames = {"UP": _df(100, 110), "DN": _df(100, 90), "FLAT": _df(100, 100.1)}
    t = {f"{b}/USDT:USDT": {"last": 1, "high": 2, "low": 1, "quoteVolume": 5e6, "percentage": 0.0}
         for b in frames}
    import utils.exchange as ex
    monkeypatch.setattr(ex, "get_ohlcv", lambda sym, tf, lim, exchange=None: frames[sym.split("-")[0]])
    b = movers.board(2, tickers=t, store=False)
    sides = {r["base"]: r["side"] for r in b["rows"]}
    assert sides["UP"] == "gainer" and sides["DN"] == "loser"
    assert {r["base"]: round(r["pct"], 1) for r in b["rows"]}["UP"] > 1
