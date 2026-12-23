"""24 Dec 2026: Distribution Short 4h (research/always_on): detection on complete 4h
bars, BTC daily trend UP only, the trade message plan, and a fire reaching the digest."""
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

import trade_digest as td
from skills import new_setups as N

DS4 = N.DIST4


def coin(seed=2, n=400):
    r = np.random.default_rng(seed)
    vol = np.where((np.arange(n) // 40) % 3 == 0, 0.004, 0.02)
    c = 10 * np.exp(np.cumsum(r.normal(0.002, vol)))
    idx = pd.date_range("2026-11-01", periods=n, freq="4h")
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * (1 + vol / 2),
                         "low": np.minimum(o, c) * (1 - vol / 2), "close": c,
                         "volume": 1e7}, index=idx)


def btc(kind="UP"):
    idx = pd.date_range("2025-12-01", periods=400, freq="1D")
    v = np.linspace(50000, 100000, 400)
    return pd.Series(v if kind == "UP" else v[::-1], index=idx)


HIT = pd.Timestamp("2026-12-13 12:00")       # seed 2: the one DS4 bar (open time)


def research_mask(d, reg_up):
    """research/always_on/run.py signals() DS on 4h bars, plus the BTC UP split."""
    x = N._ind(d)
    post_up = (x["ret120"] >= 0.50) | (x["sma50"] > x["sma200"])
    coiled = (x["bbw_pct"] <= 0.10) & post_up
    first = coiled & ~coiled.shift(fill_value=False)
    mid = (x["hh20p"] + x["ll20p"]) / 2
    ds = (first & (x["c"] < mid) & (x["qvol20"] >= N.DIST_MIN_QV) & x["sma200"].notna()).fillna(False)
    return ds & reg_up


@pytest.mark.parametrize("seed", [2, 3, 5, 9, 14, 21])
def test_detect_4h_is_the_research_rule(seed):
    d = coin(seed)
    out = N.detect_4h(d, btc("UP"), qv_factor=1.0)
    reg = N.btc_regime_4h(btc("UP"), d.index) == "UP"
    assert (out["label"] == DS4).equals(research_mask(d, reg))


def test_stop_trail_tp_and_hold():
    d = coin(2)
    out = N.detect_4h(d, btc("UP"), qv_factor=1.0)
    row, x = out.loc[HIT], N._ind(d).loc[HIT]
    assert row["label"] == DS4
    assert row["stop"] == pytest.approx(x["c"] + 3.5 * x["atr"])
    assert (row["trail_atr"], row["tp_r"], row["max_hold"]) == (3.5, 2.0, 10)


def test_btc_gate_up_only():
    d = coin(2)
    assert (N.detect_4h(d, btc("UP"), 1.0)["label"] == DS4).sum() == 1
    assert N.detect_4h(d, btc("DOWN"), 1.0)["label"].isna().all()
    # MIXED: BTC flat (close == both SMAs is neither UP nor DOWN)
    flat = pd.Series(70000.0, index=btc().index)
    assert set(N.btc_trend(flat).dropna().unique()) <= {"MIXED", "NA"}
    assert N.detect_4h(d, flat, 1.0)["label"].isna().all()
    assert N.detect_4h(d, None, 1.0)["label"].isna().all()       # no BTC: fail closed


def test_regime_comes_from_the_last_closed_daily_bar():
    b = btc("UP")
    lab = N.btc_trend(b)
    idx = pd.DatetimeIndex(["2026-12-12 20:00", "2026-12-13 00:00", "2026-12-13 20:00"])
    b2 = b.copy()
    b2.loc["2026-12-13"] = 1.0                 # crash on day D: must not affect D's 4h bars
    got = N.btc_regime_4h(b2, idx)
    # 20:00 D-1 bar closes 00:00 D -> D-1; 00:00 D bar -> D-1; 20:00 D bar closes D+1 -> D
    assert got.iloc[0] == lab.loc["2026-12-12"] and got.iloc[1] == lab.loc["2026-12-12"]
    assert got.iloc[2] == N.btc_trend(b2).loc["2026-12-13"]
    assert N.btc_regime_4h(b.loc[:"2026-12-10"], idx).eq("NA").all()   # missing day: NA


def test_liquidity_floor_scaled_for_mexc_volume():
    d = coin(2).assign(volume=1e4)             # qvol ~ $0.2M per 4h bar at price ~20
    assert N.detect_4h(d, btc(), qv_factor=1.0)["label"].isna().all()
    assert (N.detect_4h(d, btc(), qv_factor=13.4)["label"] == DS4).sum() == 1


def test_latest_uses_only_complete_bars():
    d = coin(2).loc[:HIT + pd.Timedelta(hours=4)]       # hit bar + the forming bar
    d.iloc[-1, d.columns.get_loc("close")] *= 5           # junk on the forming bar
    now = HIT + pd.Timedelta(hours=4, minutes=5)
    assert list(N.closed_4h(d, now).index[-1:]) == [HIT]
    ns = N.latest_4h(d, btc(), now, qv_factor=1.0)
    assert ns and ns["label"] == DS4 and ns["bar_open"] == HIT.isoformat()
    assert ns["close"] == pytest.approx(coin(2).loc[HIT, "close"])
    # Before the hit bar has closed: it is forming, so nothing yet
    assert N.latest_4h(d, btc(), HIT + pd.Timedelta(hours=3, minutes=59), 1.0) is None
    # Candles stop at the hit bar but it is now 8h later: stale, skipped
    assert N.latest_4h(d.loc[:HIT], btc(), HIT + pd.Timedelta(hours=8, minutes=5), 1.0) is None
    # BTC not UP: nothing
    assert N.latest_4h(d, btc("DOWN"), now, 1.0) is None


# ── trade message plan ───────────────────────────────────────────────────────
T4 = {"setup_label": DS4, "direction": "short", "condition_json": json.dumps({"atr": 0.004})}


def test_ds4_plan_signal_stop_2r_trail_4h_atr_10_days():
    p = td.plan_for({**T4, "stop": 1.014}, 1.0)
    assert p["stop"] == 1.014 and p["max_hold"] == 10
    assert p["target"] == pytest.approx(1.0 - 2 * 0.014)
    assert p["trail"] == pytest.approx(3.5 * 0.004)


def test_ds4_plan_sanity_checks():
    assert td.plan_for({**T4, "stop": 1.005}, 1.0) is None          # stop under 1% away
    assert td.plan_for({**T4, "stop": 1.7}, 1.0) is None            # over 60% away
    assert td.plan_for({**T4, "stop": 0.99}, 1.0) is None           # already through it
    assert td.plan_for({**T4, "stop": 1.1, "condition_json": "{}"}, 1.0) is None   # no ATR
    assert DS4 in td.DIGEST_SETUPS


# ── end to end: 4h scan arms, the monitor fires quietly, the digest sends it ──
@pytest.fixture
def db(tmp_path, monkeypatch):
    from triggers import db as tdb
    if tdb.get_state.__module__.endswith("supastore"):
        pytest.skip("Supabase configured: this test uses a scratch SQLite file")
    monkeypatch.setattr(tdb, "DB_PATH", tmp_path / "t.db")
    return tdb


def test_ds4_fire_reaches_the_digest(db, monkeypatch):
    import monitor
    from triggers import scan4h, outcomes
    from utils import exchange as X, telegram

    now = (HIT + pd.Timedelta(hours=4, minutes=5)).to_pydatetime()
    d = coin(2).loc[:HIT + pd.Timedelta(hours=4)]
    monkeypatch.setattr(scan4h, "_btc_daily", lambda venue: btc("UP"))
    monkeypatch.setattr(X, "list_perp_symbols", lambda venue: ["AAA-USD", "BBB-USD"])
    monkeypatch.setattr(X, "get_funding_rates", lambda syms: {})
    flat = coin(3).loc[:HIT + pd.Timedelta(hours=4)]
    res = scan4h.run_ds4_scan(now, fetch=lambda s, tf, lim: {"AAA-USD": d, "BBB-USD": flat})
    assert res["btc"] == "UP" and res["hits"] == ["AAA-USD"] and len(res["armed"]) == 1
    trg = db.get_triggers("active")[0]
    assert trg["setup_label"] == DS4 and trg["timeframe"] == "4h"
    cond = json.loads(trg["condition_json"])
    assert cond["kind"] == "enter_now_short" and cond["max_hold"] == 10
    assert cond["atr"] == pytest.approx(float(N._ind(coin(2)).loc[HIT, "atr"]))

    # Monitor poll: daily candles whose last close is the live price
    px = float(d["close"].iloc[-1])
    cl = np.r_[px * (1 + 0.01 * np.sin(np.arange(29))), px]
    daily = pd.DataFrame({"open": cl, "high": cl, "low": cl, "close": cl, "volume": 1.0},
                         index=pd.date_range("2026-11-14", periods=30, freq="1D"))
    monkeypatch.setattr(X, "get_ohlcv_batch", lambda syms, **k: {s: daily for s in syms})
    monkeypatch.setattr(X, "in_perp_universe", lambda s, v: True)
    monkeypatch.setattr(outcomes, "update_open_trades", lambda: {})
    monkeypatch.setattr(telegram, "is_configured", lambda: False)
    monkeypatch.setattr(monitor, "_fwd_flags", lambda t, c: {})
    monkeypatch.setattr(monitor, "_fired_today_counts", lambda now=None: {})
    monkeypatch.setattr("features.snapshot.snapshot", lambda *a, **k: None)   # no network
    s = monitor.poll_once()
    assert s["fired"] == 1, (s, db.get_triggers(None))
    fired = db.get_fired_trades(open_only=True)[0]
    fc = json.loads(fired["condition_json"])
    assert fc["quiet"] is True and fc["restop_at_fire"] is True

    # Trade message: the card says it is the 4h setup and carries the 4h plan
    fa = dt.datetime.fromisoformat(str(fired["fired_at"])[:19])
    later = fa + dt.timedelta(hours=6)
    msg, recs = td.prepare(later, prices={"AAA-USD": px})
    assert "Short AAA</b> (4h setup)" in msg and "Close after 10 days" in msg
    plan = json.loads(next(r for r in recs if r[0] == "plan")[2])
    assert plan["max_hold"] == 10 and plan["trail"] == pytest.approx(3.5 * cond["atr"])
    assert plan["target"] == pytest.approx(px - 2 * (fired["stop"] - px))
    # Sent once (PR #19): after delivery it is no longer pending
    assert td.deliver(msg, recs, send=lambda m: "ok") == "ok"
    assert td.pending(later) == [] and td.prepare(later, prices={"AAA-USD": px})[0] == ""


def test_scan_skips_everything_unless_btc_is_up(monkeypatch):
    from triggers import scan4h
    from utils import exchange as X
    monkeypatch.setattr(scan4h, "_btc_daily", lambda venue: btc("DOWN"))
    monkeypatch.setattr("triggers.scan.effective_deactivated", lambda: set())
    called = []
    monkeypatch.setattr(X, "list_perp_symbols", lambda v: called.append(v) or ["AAA-USD"])
    res = scan4h.run_ds4_scan(dt.datetime(2026, 12, 13, 16, 5), fetch=lambda *a: {})
    assert res["btc"] == "DOWN" and res["armed"] == [] and called == []


def test_stale_auto_decay_row_cannot_block_ds4(monkeypatch):
    from triggers import scan
    monkeypatch.setattr(scan.tdb, "get_deactivations", lambda: [
        {"setup_label": DS4, "reason": "PF 0.80 / n 30 on 2026-12-20"}])
    assert DS4 not in scan.effective_deactivated()
    monkeypatch.setattr(scan.tdb, "get_deactivations", lambda: [
        {"setup_label": DS4, "reason": "manual"}])
    assert DS4 in scan.effective_deactivated()


def test_tracker_trails_ds4_for_10_days():
    from triggers.outcomes import _mgmt
    from config import BYBIT_TRAIL
    m = _mgmt(DS4)
    assert m["trailing"] and m["max_hold"] == 10 and BYBIT_TRAIL[DS4]["k_atr"] == 3.5


# ── schedule and isolation ───────────────────────────────────────────────────
def test_ds4_slots_and_isolation(monkeypatch):
    from triggers import autoscan as A
    st = {}
    monkeypatch.setattr(A.tdb, "get_state", st.get)
    monkeypatch.setattr(A.tdb, "set_state", lambda k, v: st.__setitem__(k, v))
    t = lambda h, m: dt.datetime(2026, 12, 24, h, m, tzinfo=dt.timezone.utc)   # noqa: E731
    assert A._ds4_due(t(0, 30)).hour == 0
    assert A._ds4_due(t(4, 0)) is None                # 00:05 slot is 235 min old, 04:05 not yet
    assert A._ds4_due(t(4, 6)).hour == 4
    st[A.DS4_STATE] = t(4, 5).isoformat()
    assert A._ds4_due(t(4, 20)) is None               # already ran this slot
    st.clear()
    assert A._ds4_due(t(5, 40)) is None               # 95 min late: skipped
    sent = []
    monkeypatch.setattr(A.telegram, "send_message", lambda m: sent.append(m))

    def boom(*a, **k):
        raise RuntimeError("mexc down")
    monkeypatch.setattr("triggers.scan4h.run_ds4_scan", boom)
    monkeypatch.setattr(A, "_ds4_due", lambda now=None: t(4, 5))
    assert A._run_ds4() is False                       # logged, never raised
    assert st[A.DS4_STATE] == t(4, 5).isoformat()      # marked: not retried every poll
    assert len(sent) == 1 and "daily scans and trade messages are not affected" in sent[0]
    A._run_ds4()
    assert len(sent) == 1                              # told once a day, not every slot


# ── audit fixes: DS4 before the 7am / 7pm message, and DS keeps a short slot ──
def _arm_one(db, monkeypatch):
    """Arm one DS4 trigger and patch the monitor so a poll can fire it offline."""
    import monitor
    from triggers import scan4h, outcomes
    from utils import exchange as X, telegram
    now = (HIT + pd.Timedelta(hours=4, minutes=5)).to_pydatetime()
    d = coin(2).loc[:HIT + pd.Timedelta(hours=4)]
    monkeypatch.setattr(scan4h, "_btc_daily", lambda venue: btc("UP"))
    monkeypatch.setattr(X, "list_perp_symbols", lambda venue: ["AAA-USD"])
    monkeypatch.setattr(X, "get_funding_rates", lambda syms: {})
    scan4h.run_ds4_scan(now, fetch=lambda s, tf, lim: {"AAA-USD": d})
    px = float(d["close"].iloc[-1])
    cl = np.r_[px * (1 + 0.01 * np.sin(np.arange(29))), px]
    daily = pd.DataFrame({"open": cl, "high": cl, "low": cl, "close": cl, "volume": 1.0},
                         index=pd.date_range("2026-11-14", periods=30, freq="1D"))
    monkeypatch.setattr(X, "get_ohlcv_batch", lambda syms, **k: {s: daily for s in syms})
    monkeypatch.setattr(X, "in_perp_universe", lambda s, v: True)
    monkeypatch.setattr(outcomes, "update_open_trades", lambda: {})
    monkeypatch.setattr(telegram, "is_configured", lambda: False)
    monkeypatch.setattr(monitor, "_fwd_flags", lambda t, c: {})
    monkeypatch.setattr("features.snapshot.snapshot", lambda *a, **k: None)
    return monitor


@pytest.mark.parametrize("counts,capped", [({"short": 1, "ds4": 1}, False),
                                           ({"short": 2, "ds4": 2}, True),
                                           ({"short": 3, "ds4": 0}, True)])
def test_ds4_uses_at_most_two_short_slots(db, monkeypatch, counts, capped):
    from config import DS4_MAX_SHORTS_PER_DAY
    assert DS4_MAX_SHORTS_PER_DAY == 2
    monitor = _arm_one(db, monkeypatch)
    monkeypatch.setattr(monitor, "_fired_today_counts", lambda now=None: dict(counts))
    assert monitor.poll_once()["fired"] == 1
    fc = json.loads(db.get_fired_trades()[0]["condition_json"])
    assert bool(fc.get("basket_cap")) is capped


def test_fired_today_counts_tracks_ds4(monkeypatch):
    import monitor
    now = dt.datetime.utcnow()
    rows = [{"fired_at": now.isoformat(), "direction": "short", "setup_label": DS4},
            {"fired_at": now.isoformat(), "direction": "short", "setup_label": "Distribution Short"},
            {"fired_at": now.isoformat(), "direction": "short", "setup_label": DS4,
             "condition_json": '{"basket_cap": true}'}]
    monkeypatch.setattr(monitor.tdb, "get_fired_trades", lambda: rows)
    c = monitor._fired_today_counts(now)
    assert c["short"] == 2 and c["ds4"] == 1


def _sched(monkeypatch, st):
    from triggers import autoscan as A
    monkeypatch.setattr(A.tdb, "get_state", st.get)
    monkeypatch.setattr(A.tdb, "set_state", lambda k, v: st.__setitem__(k, v))
    monkeypatch.setattr(A.tdb, "delete_state", lambda k: st.pop(k, None))
    return A


def _utc(h, m, s=0):
    return dt.datetime(2026, 12, 24, h, m, s, tzinfo=dt.timezone.utc)


def test_ds4_runs_and_fires_before_a_message_on_a_4h_close(monkeypatch):
    import monitor
    st = {"autoscan:ds4": _utc(4, 5).isoformat()}
    A = _sched(monkeypatch, st)
    calls, slept = [], []
    monkeypatch.setattr("triggers.scan4h.run_ds4_scan",
                        lambda: calls.append("scan") or {"armed": [{"id": 7}]})
    monkeypatch.setattr(monitor, "poll_once",
                        lambda track=True, only_ids=None: calls.append(("fire", track, only_ids)) or {})
    A._ds4_before_message(_utc(8, 0, 5), sleep=slept.append)
    assert calls == ["scan", ("fire", False, {7})]
    assert slept == [55.0] and st["autoscan:ds4"] == _utc(8, 5).isoformat()
    assert A._ds4_due(_utc(8, 6)) is None                 # the :05 run is not repeated
    calls.clear()
    A._ds4_before_message(_utc(8, 2), sleep=slept.append)  # already scanned: no-op
    assert calls == []


def test_ds4_early_run_skipped_off_the_4h_close(monkeypatch):
    """AEST (7pm = 09:00 UTC), 3:30pm (04:30 / 05:30 UTC) and late catch ups: nothing early."""
    import monitor
    A = _sched(monkeypatch, {})
    calls = []
    monkeypatch.setattr("triggers.scan4h.run_ds4_scan", lambda: calls.append(1) or {})
    monkeypatch.setattr(monitor, "poll_once", lambda **k: calls.append(2) or {})
    for t in (_utc(9, 0), _utc(4, 30), _utc(5, 30), _utc(8, 25)):
        A._ds4_before_message(t, sleep=lambda s: None)
    assert calls == []


def test_run_due_message_waits_for_the_ds4_fire(monkeypatch):
    """7pm AEDT = 08:00 UTC: DS4 scan, its fire pass, then the trade message, once."""
    import monitor
    import trade_digest
    st = {"autoscan:ds4": _utc(4, 5).isoformat(), "brief:daily": "9999"}
    A = _sched(monkeypatch, st)
    order = []
    monkeypatch.setattr(A._dt, "datetime", type("D", (dt.datetime,), {
        "now": classmethod(lambda cls, tz=None: _utc(8, 0, 30))}))
    monkeypatch.setattr(A, "due", lambda now_utc=None: [])
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr("triggers.scan4h.run_ds4_scan",
                        lambda: order.append("ds4") or {"armed": [{"id": 3}]})
    monkeypatch.setattr(monitor, "poll_once", lambda **k: order.append("fire") or {})
    monkeypatch.setattr(trade_digest, "prepare", lambda **k: order.append("prepare") or ("m", []))
    monkeypatch.setattr(trade_digest, "deliver", lambda m, r: order.append("send") or "ok")
    ran = A.run_due()
    assert order == ["ds4", "fire", "prepare", "send"] and "digest" in ran
    assert A.run_due() == [] and order.count("send") == 1      # sent once


def test_run_due_message_still_sent_when_ds4_breaks(monkeypatch):
    import monitor
    import trade_digest
    st = {"autoscan:ds4": _utc(4, 5).isoformat(), "brief:daily": "9999"}
    A = _sched(monkeypatch, st)
    monkeypatch.setattr(A._dt, "datetime", type("D", (dt.datetime,), {
        "now": classmethod(lambda cls, tz=None: _utc(8, 1))}))
    monkeypatch.setattr(A, "due", lambda now_utc=None: [])
    monkeypatch.setattr(A.telegram, "send_message", lambda m: None)

    def boom():
        raise RuntimeError("mexc down")
    monkeypatch.setattr("triggers.scan4h.run_ds4_scan", boom)
    sent = []
    monkeypatch.setattr(trade_digest, "prepare", lambda **k: ("m", []))
    monkeypatch.setattr(trade_digest, "deliver", lambda m, r: sent.append(m) or "ok")
    assert "digest" in A.run_due() and sent == ["m"]
