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
    assert len(n) == 1 and "Still fine." in out[0] and "on balance I read it as healthy" in out[0]


def test_old_reads_are_not_paid_for(monkeypatch):
    monkeypatch.setattr(ow, "write", lambda *a: pytest.fail("paid for old news"))
    c = C(bybit_alerts=[_read(1, created_at=(NOW - dt.timedelta(minutes=30)).isoformat())])
    assert be.send_alerts(lambda m: True, c, NOW) == 1
