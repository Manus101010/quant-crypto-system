"""utils/bybit_eye.py against a tiny in memory stand in for the Supabase client."""
import datetime as dt
from types import SimpleNamespace as NS

from utils import bybit_eye as be

NOW = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)


class Q:
    def __init__(self, rows):
        self.rows, self.f, self.op, self.val = rows, [], "select", None

    def select(self, *_): return self
    def order(self, *_): return self
    def limit(self, *_): return self
    def insert(self, v): self.op, self.val = "insert", v; return self
    def update(self, v): self.op, self.val = "update", v; return self
    def eq(self, k, v): self.f.append(lambda r: r.get(k) == v); return self
    def is_(self, k, _): self.f.append(lambda r: r.get(k) is None); return self
    def in_(self, k, v): self.f.append(lambda r: r.get(k) in v); return self

    def execute(self):
        if self.op == "insert":
            self.rows += [{"active": True, **r} for r in self.val]
            return NS(data=self.val)
        hit = [r for r in self.rows if all(f(r) for f in self.f)]
        if self.op == "update":
            for r in hit:
                r.update(self.val)
        return NS(data=hit)

    def order(self, *a, **k): return self
    def limit(self, *a): return self

    def upsert(self, row):
        self.rows[:] = [r for r in self.rows if r.get("open_id") != row.get("open_id")]
        self.rows.append(row)
        return self


class C:
    def __init__(self, **t): self.t = t
    def rpc(self, *a): self.calls = getattr(self, "calls", []) + [a[0]]; return Q([])
    def table(self, n): return Q(self.t.setdefault(n, []))


def _alert(i, hours=0, text="a < b"):
    return {"id": i, "text": text, "delivered_at": None,
            "created_at": (NOW - dt.timedelta(hours=hours)).isoformat()}


def test_alerts_sent_once_escaped_and_old_ones_dropped():
    c, out = C(bybit_alerts=[_alert(1), _alert(2, hours=9, text="old")]), []
    assert be.send_alerts(lambda m: out.append(m) or True, c, NOW) == 1
    assert "a &lt; b" in out[0] and "old" not in out[0]
    assert be.send_alerts(lambda m: out.append(m) or True, c, NOW) == 0 and len(out) == 1


def test_failed_send_is_retried():
    c = C(bybit_alerts=[_alert(1)])
    assert be.send_alerts(lambda m: False, c, NOW) == 0
    assert c.t["bybit_alerts"][0]["delivered_at"] is None


def test_sync_adds_removes_and_never_restarts_a_closed_bot():
    c = C(bybit_watch=[{"bot_id": "1", "active": False}, {"bot_id": "2", "active": True}])
    be.sync_bots(c, {"1": {}, "3": {"symbol": "DIAUSDT"}})
    w = {r["bot_id"]: r for r in c.t["bybit_watch"]}
    assert w["1"]["active"] is False and w["2"]["active"] is False
    assert w["3"]["active"] and w["3"]["symbol"] == "DIAUSDT"


def _state(**k):
    return C(bybit_state=[{"id": 1, "error": None, "updated_at": NOW.isoformat(), "snapshot": {
        "wallet": {"totalEquity": "98765"}, "positions": [],
        "bots": [{"symbol": "DIAUSDT", "side": "short", "mark": 0.17, "funding_cost_pct_hr": 0.1145}]}, **k}])


def test_summary_line_shows_the_bot_but_never_the_balance():
    s = be.summary_line(_state(), NOW)
    assert "DIA short grid at 0.17" in s and "costs you 0.1145%/h" in s and "98765" not in s


def test_stale_or_empty():
    assert "can't read" in be.summary_line(_state(updated_at=(NOW - dt.timedelta(hours=1)).isoformat()), NOW)
    empty = _state(snapshot={"bots": [], "positions": []})
    assert be.summary_line(empty, NOW) == "" and "Nothing open" in be.status_text(empty, NOW)


def test_listen_relays_alerts_between_polls(monkeypatch):
    """An alert goes out while waiting for commands, and a relay error never stops the loop."""
    from triggers import db
    from utils import tg_commands as tg
    clock, ticks, waits = [0.0], [], []

    def get(url, timeout, params):
        waits.append(params["timeout"])
        clock[0] += params["timeout"]
        return NS(json=lambda: {"result": []})

    def relay():
        ticks.append(clock[0])
        if len(ticks) == 2:
            raise RuntimeError("supabase down")

    monkeypatch.setattr(tg, "TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(tg, "TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(tg, "time", NS(time=lambda: clock[0], sleep=lambda s: None))
    monkeypatch.setattr(tg, "requests", NS(get=get))
    monkeypatch.setattr(db, "get_state", lambda k: "0")
    monkeypatch.setattr(be, "relay", relay)
    tg.listen(900)
    assert len(ticks) == 45 and max(waits) == 20


def test_pasted_bot_id_shows_the_whole_setup_and_starts_a_read(monkeypatch):
    from triggers import db
    from utils import tg_commands
    s, out = {}, []
    monkeypatch.setattr(db, "get_state", s.get)
    monkeypatch.setattr(db, "set_state", s.__setitem__)
    monkeypatch.setattr(tg_commands, "handle", lambda t: out.append(t) or "ok")
    assert "Got the Bot ID" in be.answer("652095702951831222") and out == ["/addbot 652095702951831222"]
    d = {"min_price": "0.045", "max_price": "0.056", "cell_number": 88, "leverage": "7", "total_investment": "185.6198", "pnl_per": "0.1498",
         "stop_loss_price": "", "take_profit_price": "0", "stop_loss_per": "", "trailing_stop_per": ""}
    c, sent = C(bybit_state=[{"id": 1, "snapshot": {"bots": []}}]), []
    be._await_bot(c, sent.append)
    assert sent == [] and s[be.AWAIT]                                # not in yet: keep waiting
    c.t["bybit_state"][0]["snapshot"]["bots"] = [{"bot_id": "652095702951831222", "symbol": "ATUSDT", "side": "short", "mark": 0.0505, "liq": 0.0585, "detail": d}]
    be._await_bot(c, sent.append)
    assert "0.045 to 0.056" in sent[0] and "88 grids" in sent[0] and "7x" in sent[0] and "No stop loss is set" in sent[0] and "15.8% away" in sent[0]
    assert "run_overwatch" in c.calls and not s[be.AWAIT]
    assert "No stop" not in be.bot_setup({"symbol": "ATUSDT", "side": "short", "detail": {**d, "stop_loss_price": "0.057"}})


# ── 10pm on his clock ─────────────────────────────────────────────────────────
def _bed(monkeypatch, snap, when, state=None, age=1):
    import config
    from triggers import db
    monkeypatch.setattr(config, "TRAVEL", [("2026-12-13", "2027-01-06", "Europe/Dublin")])
    state = {} if state is None else state
    monkeypatch.setattr(db, "get_state", state.get)
    monkeypatch.setattr(db, "set_state", state.__setitem__)
    now = dt.datetime.fromisoformat(when).replace(tzinfo=dt.timezone.utc)
    c = C(bybit_state=[{"id": 1, "snapshot": snap, "error": None, "updated_at": (now - dt.timedelta(minutes=age)).isoformat()}])
    return c, now, state


def _grid(**d):
    return {"bots": [{"bot_id": "1", "symbol": "FIGHTUSDT", "side": "short", "detail": {"stop_loss_price": "", "stop_loss_per": "", "trailing_stop_per": "0", **d}}]}


def test_bedtime_waits_for_10pm_where_he_is(monkeypatch):
    for when, due in (("2026-12-28T21:59:00", False), ("2026-12-28T22:00:00", True)):
        c, now, _ = _bed(monkeypatch, _grid(), when)
        assert bool(be.bedtime(c, now)) is due
    for when, due in (("2027-01-10T10:59:00", False), ("2027-01-10T11:00:00", True)):   # back in Sydney
        c, now, _ = _bed(monkeypatch, _grid(), when)
        assert bool(be.bedtime(c, now)) is due


def test_bedtime_is_said_once(monkeypatch):
    c, now, state = _bed(monkeypatch, _grid(), "2026-12-28T22:00:00")
    out = []
    be._bedtime(c, lambda m: False)                     # Telegram refused: try again
    assert not state
    monkeypatch.setattr(be, "bedtime", lambda c, f=be.bedtime: f(c, now))
    be._bedtime(c, lambda m: out.append(m) or True)
    be._bedtime(c, lambda m: out.append(m) or True)
    assert len(out) == 1
    assert "Your FIGHT short bot has no Stop Loss and no Trailing Stop." in out[0] and "USDT to <b>%</b>" in out[0]
    assert "price" not in out[0]


def test_bedtime_is_quiet_when_either_stop_is_on(monkeypatch):
    for d in ({"stop_loss_price": "0.022"}, {"stop_loss_per": "0.2"}, {"trailing_stop_per": "0.05"}):
        c, now, state = _bed(monkeypatch, _grid(**d), "2026-12-28T22:00:00")
        sent = []
        be.bedtime(c, now)[1] and sent.append(1)
        assert not sent
    c, now, _ = _bed(monkeypatch, {"bots": []}, "2026-12-28T22:00:00")
    assert be.bedtime(c, now) == ("2026-12-28", "")


def test_bedtime_says_when_it_cannot_see(monkeypatch):
    snap = {"bots": [], "fresh": {"id": "open:1"}, "manual": {"symbol": "BTWUSDT", "side": "short"}}
    c, now, _ = _bed(monkeypatch, snap, "2026-12-28T22:00:00")
    said = be.bedtime(c, now)[1]
    assert "can't see whether your BTW short bot has a stop" in said and "no Stop Loss and" not in said
    for snap, text in (({"bots": [], "fresh": {"id": "open:unsure", "unsure": "many"}}, "bots without a Bot ID"),
                       ({"bots": [{"bot_id": "9", "symbol": "ATUSDT", "side": "long", "error": "status 1"}]}, "your AT long bot")):
        c, now, _ = _bed(monkeypatch, snap, "2026-12-28T22:00:00")
        assert text in be.bedtime(c, now)[1]


def test_bedtime_does_not_guess_from_an_old_reading(monkeypatch):
    c, now, _ = _bed(monkeypatch, _grid(), "2026-12-28T22:00:00", age=30)
    assert be.bedtime(c, now) is None


def test_no_stop_message_asks_for_a_price():
    from desk import grid_ideas as gi
    d = {"mode": "short", "coin": "ZIL", "score": 7, "lo": 1.0, "hi": 2.0, "grids": 10, "leverage": 3, "investment": 50, "stop": 2.1, "tp": 0.9, "max_hold_h": 3, "why": "x"}
    t = gi.idea_text(0, d)
    assert "Stop Loss <b>20%</b>" in t and "Stop <b>" not in t and "wrong past" in t
    assert "<b>%</b>" in be.STOP_STEPS and "All Trading Bots" in be.STOP_STEPS and "No price needed" in be.STOP_STEPS


def test_bot_setup_shows_where_the_trailing_stop_closes():
    d = {"trailing_stop_per": "0.05", "trailing_stop_exit_equity": "388.23", "equity": "407.93", "pnl_per": "0.1449835", "stop_loss_per": ""}
    t = be.bot_setup({"symbol": "FIGHTUSDT", "side": "short", "detail": d})
    assert "trailing stop 5% (closes at about +9.0%)" in t and "No stop loss" not in t
