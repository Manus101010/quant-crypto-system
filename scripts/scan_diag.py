"""Why does the cloud scan find 0 candidates? Fetch the universe like the scan does,
report coverage, fetch errors, and what the live setup rules see. Read only."""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd  # noqa: E402
from utils import exchange as X  # noqa: E402
from skills import new_setups as N  # noqa: E402
from config import LIVE_VOLUME_FACTOR, AUTO_SCAN_PARAMS  # noqa: E402

N.QV_SOURCE_FACTOR = float(LIVE_VOLUME_FACTOR)
# Same universe as the live scan and scripts/cloud_check.py: the Bybit perps
# (saved list data/bybit_perps.json on geo-blocked hosts, candles from MEXC perps).
VENUE = "bybit" if AUTO_SCAN_PARAMS.get("source", "bybit_perps") == "bybit_perps" else "mexc"
tk = X.list_perp_symbols(VENUE)
print("DIAG universe:", len(tk), "geo:", sorted(X._geo_blocked))
print("DIAG mexc perp map size:", sum(1 for k in X._perp_info if k.startswith("mexc:")))
ohlc = X.get_ohlcv_batch(tk, timeframe="1d", limit=400, exchange=VENUE)
got = {k: v for k, v in ohlc.items() if v is not None and not v.empty}
print("DIAG candles for:", len(got), "of", len(tk))
print("DIAG fetch fail reasons:", dict(X._perp_fail.most_common(5)))
lens = Counter(min(len(v) // 100 * 100, 400) for v in got.values())
print("DIAG bar counts (floored to 100):", dict(sorted(lens.items())))
miss = [t for t in tk if t not in got][:15]
print("DIAG sample missing:", miss)
btc = got.get("BTC-USD")
print("DIAG BTC rows:", None if btc is None else len(btc), "last:", None if btc is None else str(btc.index[-1]))
hits = Counter()
recent = []
for t, d in got.items():
    try:
        if "quote_volume" not in d:
            d = d.assign(quote_volume=d["volume"] * d["close"])
        x = N.detect(d, btc["close"] if btc is not None else None)
        lab = x["label"].iloc[-15:]
        for ts, l in lab.dropna().items():
            hits[l] += 1
            recent.append((t, str(ts.date()), l))
    except Exception as exc:  # noqa: BLE001
        hits["ERR " + type(exc).__name__ + ": " + str(exc)[:60]] += 1
print("DIAG setup hits in last 15 daily bars:", dict(hits))
print("DIAG recent:", sorted(recent, key=lambda r: r[1])[-20:])
try:   # Distribution Short 4h: BTC gate and hits on the last 15 complete 4h bars
    from triggers.scan4h import btc_regime_now
    now = pd.Timestamp.now("UTC").tz_localize(None)
    reg = btc_regime_now(btc["close"] if btc is not None else None, now)
    print("DIAG DS4 BTC daily trend:", reg, "(DS4 only trades when UP)")
    h4 = X.get_ohlcv_batch(tk, timeframe="4h", limit=320, exchange=VENUE)
    n4, rec4 = 0, []
    for t, d in h4.items():
        x = N.detect_4h(N.closed_4h(d, now), btc["close"] if btc is not None else None)
        for ts, l in x["label"].iloc[-15:].dropna().items():
            n4 += 1
            rec4.append((t, str(ts), l))
    print("DIAG DS4 4h candles for:", len(h4), "| hits in last 15 4h bars:", n4, sorted(rec4, key=lambda r: r[1])[-10:])
except Exception as exc:  # noqa: BLE001
    print("DIAG DS4 check failed:", exc)
try:
    from triggers import db
    print("DIAG deactivated (raw):", db.get_deactivated())
    from triggers.scan import effective_deactivated
    print("DIAG deactivated (effective):", effective_deactivated())
except Exception as exc:  # noqa: BLE001
    print("DIAG deactivated check failed:", exc)
try:
    from backtesting.crypto_validation import validated_labels
    print("DIAG validated labels:", validated_labels())
except Exception as exc:  # noqa: BLE001
    print("DIAG validation failed:", exc)
