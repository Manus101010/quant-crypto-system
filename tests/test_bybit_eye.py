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
