"""Overwatch's AI wording: the daily cap, the number check and the backup wording."""
import datetime as dt
from types import SimpleNamespace as NS

import pytest

from tests.test_bybit_eye import C, NOW
from utils import bybit_eye as be
from utils import overwatch_ai as ow

FACTS = {"state": "WATCH", "symbol": "CATIUSDT", "side": "long", "pnl": 48.41, "price": 0.05163, "turnLevel": 0.049123}
RULE = "CATIUSDT long: WATCH (test)\nP&L +48.41 USDT"


@pytest.fixture
def store(monkeypatch):
    from triggers import db
    d = {}
    monkeypatch.setattr(db, "get_state", d.get)
    monkeypatch.setattr(db, "set_state", d.__setitem__)
    return d


def claude(text, calls=None, tin=3000, tout=300):
    def create(**k):
        if calls is not None:
            calls.append(k["model"])
        return NS(content=[NS(type="text", text=text)], usage=NS(input_tokens=tin, output_tokens=tout), stop_reason="end_turn")
    return NS(messages=NS(create=create))


GOOD = "VERDICT: HEALTHY\nUp 48.41 USDT. Strong \u2014 for now. I'd change my mind on a 15m close below 0.04912."


def test_change_uses_sonnet_update_uses_haiku_and_cost_is_booked(store):
    calls = []
    a = ow.write("ow_change", FACTS, RULE, claude(GOOD, calls))
    b = ow.write("ow_update", FACTS, RULE, claude(GOOD, calls))
    assert calls == ["claude-sonnet-5-6", "claude-haiku-5-5"]
    assert a["cost"] == pytest.approx(0.009) and b["cost"] == pytest.approx(0.00045)
    assert ow.spent_today() == pytest.approx(0.00945, abs=1e-5) and "\u2014" not in a["text"] and a["verdict"] == "HEALTHY"


def test_never_spends_past_the_cap(store):
    calls = []
    while ow.write("ow_change", FACTS, RULE, claude(GOOD, calls, 6000, 1200)):
        assert len(calls) < 100
    assert calls and ow.spent_today() <= ow.DAILY_CAP_USD
    n = len(calls)
    assert ow.write("ow_change", FACTS, RULE, claude(GOOD, calls)) is None and len(calls) == n


def test_failed_call_still_counts_towards_the_cap(store):
    def boom(**_):
        raise RuntimeError("timeout")
    assert ow.write("ow_change", FACTS, RULE, NS(messages=NS(create=boom))) is None
    assert ow.spent_today() > 0


@pytest.mark.parametrize("bad", ["Looks fine", "VERDICT: MOON\nhi", "VERDICT: WATCH\nTarget is 0.0999."])
def test_odd_replies_and_invented_numbers_are_refused(store, bad):
    assert ow.write("ow_update", FACTS, RULE, claude(bad)) is None


def _read(i, key="ow:g", **k):
    return {"id": i, "key": key, "text": RULE, "kind": "ow_update", "facts": FACTS, "delivered_at": None, "created_at": NOW.isoformat(), **k}


def test_backup_wording_and_only_the_newest_read_is_sent(monkeypatch):
    monkeypatch.setattr(ow, "write", lambda *a: None)
    c, out = C(bybit_alerts=[_read(1), _read(2), {"id": 3, "key": "liq", "text": "liq close", "delivered_at": None, "created_at": NOW.isoformat()}]), []
    assert be.send_alerts(lambda m: out.append(m) or True, c, NOW) == 2
    assert "liq close" in out[0] and "Overwatch" in out[1] and "P&L +48.41" in out[1].replace("&amp;", "&")
    assert all(r["delivered_at"] for r in c.t["bybit_alerts"])


def test_a_retry_reuses_the_paid_wording(monkeypatch):
    n = []
    monkeypatch.setattr(ow, "write", lambda *a: n.append(1) or {"text": "Still fine.", "verdict": "HEALTHY", "cost": 0.01})
    c, out = C(bybit_alerts=[_read(1)]), []
    be.send_alerts(lambda m: False, c, NOW)
    assert c.t["bybit_alerts"][0]["delivered_at"] is None
    be.send_alerts(lambda m: out.append(m) or True, c, NOW)
    assert len(n) == 1 and "Still fine." in out[0]


def test_old_reads_are_not_paid_for(monkeypatch):
    monkeypatch.setattr(ow, "write", lambda *a: pytest.fail("paid for old news"))
    c = C(bybit_alerts=[_read(1, created_at=(NOW - dt.timedelta(minutes=30)).isoformat())])
    assert be.send_alerts(lambda m: True, c, NOW) == 1


FRESH = {"id": "open:1798208927", "invested": 438.79, "equity": 437.0}


def _world(monkeypatch, fresh=FRESH, **k):
    from triggers import db
    d = {}
    monkeypatch.setattr(db, "get_state", d.get)
    monkeypatch.setattr(db, "set_state", d.__setitem__)
    return C(bybit_state=[{"id": 1, "updated_at": NOW.isoformat(), "snapshot": {"bots": [], "positions": [], "fresh": fresh}}],
             overwatch_config=[{"id": 1, "live": True, "last_ok": NOW.isoformat(), "last_error": None}], **k)


@pytest.mark.parametrize("said,coin,side", [("CATI long", "CATIUSDT", "long"), ("cati Short", "CATIUSDT", "short"),
                                            ("CATIUSDT long", "CATIUSDT", "long"), ("$1000PEPE long.", "1000PEPEUSDT", "long")])
def test_naming_the_coin_is_enough(monkeypatch, said, coin, side):
    c = _world(monkeypatch)
    assert "Got it" in be.answer(said, c)
    assert c.t["overwatch_manual"] == [{"open_id": "open:1798208927", "symbol": coin, "side": side}]


def test_ordinary_chat_is_ignored_and_nothing_new_is_explained(monkeypatch):
    c = _world(monkeypatch)
    for t in ("thanks", "how long", "should I go long here", "go short", "ok"):
        assert be.answer(t, c) is None
    c = _world(monkeypatch, fresh=None)
    assert "can't see a new grid bot" in be.answer("CATI long", c)
    assert "overwatch_manual" not in c.t


def test_new_bot_question_has_buttons_and_is_asked_once(monkeypatch):
    c = _world(monkeypatch, overwatch_state=[{"symbol": "CATIUSDT", "side": "long"}], bybit_alerts=[
        {"id": i, "key": "new", "kind": "ask_coin", "text": "New grid bot spotted", "delivered_at": None, "created_at": NOW.isoformat()} for i in (1, 2)])
    out = []
    be.send_alerts(lambda m, buttons=None: out.append((m, buttons)) or True, c, NOW)
    assert len(out) == 1 and out[0][1][:2] == ["CATI long", "CATI short"]
    assert all(r["delivered_at"] for r in c.t["bybit_alerts"])


def test_watchdog_speaks_once_when_blind_and_once_when_back(monkeypatch):
    c = _world(monkeypatch)
    assert be.health(c, NOW) is None
    late = NOW + dt.timedelta(minutes=30)
    assert "stopped seeing" in be.health(c, late) and be.health(c, late) is None
    assert "back" in be.health(c, NOW)


def test_watchdog_notices_overwatch_failing_on_an_open_trade(monkeypatch):
    c = _world(monkeypatch)
    c.t["bybit_state"][0]["snapshot"]["positions"] = [{"symbol": "X"}]
    c.t["overwatch_config"][0].update(last_ok=(NOW - dt.timedelta(minutes=25)).isoformat(), last_error="XUSDT: price data is old")
    assert "price data is old" in be.health(c, NOW)


def test_empty_credit_is_mentioned_once_a_day(monkeypatch):
    c = _world(monkeypatch, bybit_alerts=[_read(1)])
    monkeypatch.setattr(ow, "write", lambda *a: None)
    monkeypatch.setattr(ow, "last_error", "BadRequestError")
    out = []
    be.send_alerts(lambda m: out.append(m) or True, c, NOW)
    c.t["bybit_alerts"].append(_read(2))
    be.send_alerts(lambda m: out.append(m) or True, c, NOW)
    assert "credit may have run out" in out[0] and "credit" not in out[1]


def test_honest_rounding_passes_and_made_up_numbers_do_not():
    src = '{"oi1h":-0.9162,"price":0.06277,"level":0.05999,"pnl":-1.723,"rsi":84.19,"minutesOpen":51}'
    assert ow.unknown_numbers("Down 1.72. Open interest fell 0.9% in 51 minutes, RSI 84, price 0.0628.", src) == []
    assert ow.unknown_numbers("Target 0.0550, up 7.5%, RSI 91.", src) == [0.055, 7.5, 91.0]


def test_get_out_only_with_reasons_and_never_softened(store):
    out = "VERDICT: GET OUT\nI would close this. You are down 32.8%, past your 25% limit."
    f = {**FACTS, "state": "GET OUT", "pnlPct": -32.84, "exitReasons": ["you are down 32.8%, past your own 25% limit"]}
    assert ow.write("ow_change", f, RULE, claude(out))["verdict"] == "GET OUT"
    assert ow.write("ow_change", f, RULE, claude(GOOD)) is None          # softened: plain wording is used
    assert ow.write("ow_change", FACTS, RULE, claude(out)) is None       # no reason: Claude can't invent one


def test_one_verdict_the_more_careful_one():
    r = {"id": 1, "kind": "ow_update", "text": "x\ny", "created_at": NOW.isoformat(), "ai_text": "Down.", "ai_verdict": "WATCH",
         "facts": {"state": "HEALTHY", "symbol": "ATUSDT", "side": "long"}}
    m = be._overwatch(r, NOW)["message"]
    assert "Watch" in m and "ealthy" not in m
    r["facts"]["state"] = "GET OUT"
    assert "🚨" in be._overwatch(r, NOW)["message"]
