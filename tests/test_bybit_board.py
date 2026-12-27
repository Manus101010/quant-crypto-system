"""Ideas from Bybit's own market, his local message times, and the hand over to Overwatch."""
import datetime as dt
import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from desk import bybit_board as bb
from desk import grid_ideas as gi
from utils import bybit_eye as be

T0 = dt.datetime(2026, 12, 25, 19, 0, tzinfo=dt.timezone.utc)


def bars(a, b, n=120, h=1):
    c = np.linspace(a, b, n)
    return [[int((T0 - dt.timedelta(hours=h * (n - i))).timestamp() * 1000), x, x * 1.004, x * 0.996, x, 1e6] for i, x in enumerate(c)]


def snap(age_s=10):
    rows = [{"base": "CATI", "pct": 48.0, "qv": 44e6, "last": 0.0615, "h1": bars(0.03, 0.0615), "h4": bars(0.02, 0.0615, 60, 4)},
            {"base": "ICNT", "pct": -13.0, "qv": 9e6, "last": 0.2, "h1": bars(0.4, 0.2), "h4": bars(0.6, 0.2, 60, 4)}]
    return {"data": {"seen": 69, "rows": rows}, "data_at": (T0 - dt.timedelta(seconds=age_s)).isoformat(), "error": None}


class Feed:
    """A database whose snapshot becomes `after` once a refresh is asked for."""
    def __init__(self, now, after=None): self.now, self.after, self.calls = now, after, 0
    def table(self, _): return self
    def select(self, *_): return self
    def eq(self, *_): return self
    def rpc(self, *_):
        self.calls += 1
        self.now = self.after or self.now
        return self
    def execute(self): return NS(data=[self.now] if self.now else [])


def test_fresh_snapshot_is_used_and_an_old_one_is_refreshed():
    f = Feed(snap(10))
    assert bb.fetch(f, clock=lambda: T0, sleep=lambda s: None) and f.calls == 0
    f = Feed(snap(9000), snap(5))
    assert bb.fetch(f, clock=lambda: T0, sleep=lambda s: None)["data_at"] == snap(5)["data_at"] and f.calls == 1


def test_a_dead_feed_is_refused_not_used_silently():
    with pytest.raises(RuntimeError):
        bb.fetch(Feed(snap(9000)), clock=lambda: T0, sleep=lambda s: None)


def test_board_comes_from_bybit_and_sees_the_top_gainer(monkeypatch):
    monkeypatch.setattr(bb, "fetch", lambda c=None: snap())
    b = bb.board(15, store=False)
    assert b["venue"] == "Bybit" and b["seen"] == 69 and b["t"] == "2026-12-25T18:59"
    assert [r["base"] for r in b["rows"]] == ["CATI", "ICNT"]
    assert b["rows"][0]["state"] == "STILL RUNNING" and b["rows"][1]["state"] != "NO DATA"
    board, note = gi.load_board(T0.replace(tzinfo=None))
    assert board["venue"] == "Bybit" and note == ""


def test_falls_back_to_mexc_and_says_so(monkeypatch):
    from desk import movers
    gi._board_cache.clear()
    monkeypatch.setattr(movers, "board", lambda *a, **k: {"t": "x", "rows": []})
    assert "MEXC" in gi.load_board()[1]
    gi._board_cache.clear()


def test_quiet_slot_is_never_silent():
    t = gi.quiet_text({"venue": "Bybit", "seen": 69, "rows": [{"base": "CATI", "side": "gainer", "pct": 48, "state": "STRETCHED UP"}]})
    assert "69 Bybit coins" in t and "CATI" in t and "not rolling over yet" in t
    assert "couldn't read" in gi.quiet_text(None)


def test_messages_follow_his_clock(monkeypatch):
    import config
    from triggers import autoscan
    monkeypatch.setattr(config, "TRAVEL", [("2026-12-13", "2027-01-06", "Europe/Dublin")])
    at = lambda *a: autoscan._slot_time("Australia/Sydney", "07:00", dt.datetime(*a, tzinfo=dt.timezone.utc))
    assert at(2026, 12, 26, 9).hour == 7                    # 7am in Dublin
    assert at(2027, 1, 7, 9).hour == 20                     # 7am in Sydney again


def test_naming_a_bot_links_it_to_the_idea(monkeypatch):
    from triggers import db
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    d = {"id": "a:ZIL", "t": now.isoformat(), "coin": "ZIL", "mode": "short", "state": "STILL DUMPING", "agent": "Undertow", "stop": 0.0011087, "tp": 0.0008242, "max_hold_h": 3}
    s = {"grid_ideas:index": json.dumps([{"id": "a:ZIL", "t": d["t"], "coin": "ZIL", "state": d["state"]}]), "grid_idea:a:ZIL": json.dumps(d)}
    monkeypatch.setattr(db, "get_state", s.get)
    monkeypatch.setattr(db, "set_state", s.__setitem__)
    from tests.test_bybit_eye import C
    fresh = {"id": "open:1", "opened": dt.datetime.now(dt.timezone.utc).timestamp()}
    c = C(bybit_state=[{"id": 1, "snapshot": {"fresh": fresh}}])
    assert be._coin_buttons(c)[0] == "ZIL short"
    r = be.answer("ZIL short", c)
    assert "Undertow's idea" in r and "0.0011087" in r and json.loads(s["grid_idea:a:ZIL"])["taken"] is True
    assert "in under a minute" in r and "run_overwatch" in c.calls and "Stop Loss" in r
    assert "your own trade" in be.answer("CATI long", c)
    fresh["opened"] += 4.4 * 3600                        # opened hours after the idea: its plan no longer counts
    s["grid_idea:a:ZIL"] = json.dumps({**d, "entry": 0.001014})
    r = be.answer("ZIL short", c)
    assert "out of date" in r and "Its plan" not in r and "taken" not in json.loads(s["grid_idea:a:ZIL"])


def test_buttons_put_the_coin_he_just_traded_first(monkeypatch):
    from tests.test_bybit_eye import C
    monkeypatch.setattr(be, "_recent_ideas", lambda hours=12: [{"coin": x, "mode": "long"} for x in ("PLAYSOUT", "ALGO", "AT")])
    c = C(overwatch_state=[{"symbol": "ATUSDT", "side": "long", "updated_at": "x"}])
    monkeypatch.setattr(bb, "fetch", lambda c=None: (_ for _ in ()).throw(RuntimeError("down")))
    assert be._coin_buttons(c) == ["AT long", "AT short", "PLAYSOUT long", "ALGO long"]


def test_buttons_lead_with_what_is_moving_now(monkeypatch):
    from tests.test_bybit_eye import C
    row = lambda b, was, last, pct: {"base": b, "last": last, "pct": pct, "h1": [[0, 1, 1, 1, was, 1]] * 6}
    data = {"rows": [row("AT", 1, 1.01, 40), row("ZEC", 1, 1.0, 9), row("BLESS", 1, 1.09, 14), row("ICNT", 1, 0.95, -13)]}
    monkeypatch.setattr(bb, "fetch", lambda c=None: {"data": data})
    b = be._coin_buttons(C(overwatch_state=[{"symbol": "ATUSDT", "side": "short", "updated_at": "x"}]))
    assert b[:4] == ["BLESS long", "BLESS short", "ICNT long", "ICNT short"] and "AT short" in b and len(b) <= 10


def test_ideas_command(monkeypatch):
    from agents import team
    monkeypatch.setattr(team, "on_demand", lambda now=None: "IDEAS")
    for t in ("ideas", "Ideas?", "/ideas", "idea"):
        assert be.answer(t, object()) == "IDEAS"
