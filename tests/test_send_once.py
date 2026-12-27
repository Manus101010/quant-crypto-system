"""17 Dec 2026: each trade goes out at most once, even if the database or Telegram
fails around the send (crash after the action but before it is recorded)."""
import datetime as dt

import pytest
import requests

import trade_digest as td
from utils import telegram


class Store:
    def __init__(self, fail_set=False):
        self.d, self.fail_set = {}, fail_set

    def get(self, k):
        return self.d.get(k)

    def set(self, k, v):
        if self.fail_set:
            raise RuntimeError("db down")
        self.d[k] = v

    def delete(self, k):
        self.d.pop(k, None)


@pytest.fixture
def store(monkeypatch):
    s = Store()
    monkeypatch.setattr(td.tdb, "get_state", s.get)
    monkeypatch.setattr(td.tdb, "set_state", s.set)
    monkeypatch.setattr(td.tdb, "delete_state", s.delete)
    monkeypatch.setattr(td.tdb, "set_outcome", lambda i, p: s.d.__setitem__(f"outcome:{i}", p["outcome"]))
    return s


RECS = [("plan", 5, '{"entry": 1}'), ("skip", 6, None)]


def test_plans_saved_before_the_send(store):
    seen = []
    status = td.deliver("msg", RECS, send=lambda m: seen.append(dict(store.d)) or "ok")
    assert status == "ok"
    assert "plan:5" in seen[0]                       # already saved when the send happened
    assert store.d["digest_skip:6"] == "1" and store.d["outcome:6"] == "skipped"


def test_definite_failure_releases_for_retry(store):
    assert td.deliver("msg", RECS, send=lambda m: "failed") == "failed"
    assert "plan:5" not in store.d and "digest_skip:6" not in store.d


def test_unknown_delivery_is_never_resent(store):
    assert td.deliver("msg", RECS, send=lambda m: "unknown") == "unknown"
    assert "plan:5" in store.d                       # kept: next poll will not resend it


def test_database_down_means_nothing_is_sent(store):
    store.fail_set = True
    sent = []
    assert td.deliver("msg", RECS, send=lambda m: sent.append(m) or "ok") == "claim_failed"
    assert sent == []


def test_slot_not_resent_when_saving_skips_fails_after_send(store, monkeypatch):
    from triggers import autoscan
    monkeypatch.setattr(autoscan.tdb, "get_state", store.get)
    monkeypatch.setattr(autoscan.tdb, "set_state", store.set)
    monkeypatch.setattr(autoscan.tdb, "delete_state", store.delete)
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: (
        None if store.get("digest:15:30") else ("digest:15:30", dt.datetime(2026, 12, 17, 4, 30))))
    monkeypatch.setattr(autoscan, "_brief_due", lambda: None)
    monkeypatch.setattr(autoscan, "due", lambda: [])
    monkeypatch.setattr(td, "prepare", lambda: ("msg", RECS))
    monkeypatch.setattr(telegram, "is_configured", lambda: True)
    sends = []

    def send(m):
        sends.append(m)
        store.fail_set = True                        # database dies right after the send
        return "ok"
    monkeypatch.setattr(telegram, "send_message_status", send)
    autoscan.run_due()
    store.fail_set = False
    autoscan.run_due()                               # next poll, same slot window
    assert len(sends) == 1 and store.d.get("plan:5")


def test_failed_send_retries_next_poll(store, monkeypatch):
    from triggers import autoscan
    monkeypatch.setattr(autoscan.tdb, "get_state", store.get)
    monkeypatch.setattr(autoscan.tdb, "set_state", store.set)
    monkeypatch.setattr(autoscan.tdb, "delete_state", store.delete)
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: (
        None if store.get("digest:15:30") else ("digest:15:30", dt.datetime(2026, 12, 17, 4, 30))))
    monkeypatch.setattr(autoscan, "_brief_due", lambda: None)
    monkeypatch.setattr(autoscan, "due", lambda: [])
    monkeypatch.setattr(td, "prepare", lambda: ("msg", RECS))
    monkeypatch.setattr(telegram, "is_configured", lambda: True)
    results = iter(["failed", "ok"])
    sends = []
    monkeypatch.setattr(telegram, "send_message_status", lambda m: sends.append(m) or next(results))
    autoscan.run_due()
    assert "digest:15:30" not in store.d and "plan:5" not in store.d
    autoscan.run_due()
    assert len(sends) == 2 and store.d["digest:15:30"] and store.d["plan:5"]


def test_telegram_status_split():
    assert telegram._failed_or_unknown(requests.exceptions.ConnectTimeout("x")) == "failed"
    assert telegram._failed_or_unknown(requests.exceptions.ConnectionError(
        "Max retries exceeded (Caused by NewConnectionError('refused'))")) == "failed"
    assert telegram._failed_or_unknown(requests.exceptions.ReadTimeout("x")) == "unknown"
    assert telegram._failed_or_unknown(requests.exceptions.ConnectionError(
        "Connection aborted, RemoteDisconnected")) == "unknown"


def test_brief_still_goes_out_when_plans_cannot_be_saved(store, monkeypatch):
    from triggers import autoscan
    import morning_brief
    def set_state(k, v):                             # brief marker saves, plans can't
        if k.startswith("plan:"):
            raise RuntimeError("db down")
        store.d[k] = v
    monkeypatch.setattr(autoscan.tdb, "set_state", set_state)
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: None)
    monkeypatch.setattr(autoscan, "_brief_due", lambda: dt.datetime(2026, 12, 17, 20, 0))
    monkeypatch.setattr(autoscan, "due", lambda: [])
    monkeypatch.setattr(td, "prepare", lambda header=None: ("TRADES", RECS))
    monkeypatch.setattr(morning_brief, "build_brief", lambda new_trades="", grid="": f"brief[{new_trades}]")
    monkeypatch.setattr(telegram, "is_configured", lambda: True)
    sent = []
    monkeypatch.setattr(telegram, "send_message_status", lambda m: sent.append(m) or "ok")
    autoscan.run_due()
    assert sent == ["brief[]"] and "plan:5" not in store.d                       # brief arrived, trades held for 3:30pm


def test_5xx_counts_as_unknown_and_token_is_scrubbed(monkeypatch):
    class R:
        def __init__(self, code):
            self.status_code, self.text = code, ""
    monkeypatch.setattr(telegram, "is_configured", lambda: True)
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "SECRET123")
    monkeypatch.setattr(telegram.requests, "post", lambda *a, **k: R(502))
    assert telegram.send_message_status("x") == "unknown"
    monkeypatch.setattr(telegram.requests, "post", lambda *a, **k: R(429))
    assert telegram.send_message_status("x") == "failed"
    assert "SECRET123" not in telegram._safe(Exception("https://api.telegram.org/botSECRET123/send"))


def test_unknown_sends_a_price_free_notice(store, monkeypatch):
    notes = []
    monkeypatch.setattr(telegram, "send_message", lambda m, **k: notes.append(m) or True)
    td.deliver("msg", RECS, send=lambda m: "unknown")
    assert len(notes) == 1 and "/open" in notes[0]


def test_7am_ideas_get_their_own_pinned_message(store, monkeypatch):
    from triggers import autoscan
    from desk import grid_ideas
    import morning_brief
    store.d["ideas:pinned"] = "7"
    monkeypatch.setattr(autoscan.tdb, "get_state", store.d.get)
    monkeypatch.setattr(autoscan.tdb, "set_state", store.d.__setitem__)
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: None)
    monkeypatch.setattr(autoscan, "_brief_due", lambda: dt.datetime(2026, 12, 27, 7, 0))
    monkeypatch.setattr(autoscan, "_ds4_before_message", lambda: None)
    monkeypatch.setattr(autoscan, "due", lambda: [])
    monkeypatch.setattr(autoscan, "_run_ds4", lambda now=None: False)
    monkeypatch.setattr(autoscan, "_sections", lambda header=None: ("", [], "GRID", [{"coin": "HOME"}]))
    monkeypatch.setattr(morning_brief, "build_brief", lambda new_trades="", grid="": f"brief[{grid}]")
    monkeypatch.setattr(telegram, "is_configured", lambda: True)
    sent, pins, rec = [], [], []

    def send(m):
        sent.append(m)
        telegram.last_message_id = 100 + len(sent)
        return "ok"
    monkeypatch.setattr(telegram, "send_message_status", send)
    monkeypatch.setattr(telegram, "pin", lambda new, old=None: pins.append((new, old)) or True)
    monkeypatch.setattr(grid_ideas, "record", lambda ideas, status: rec.append(status))
    autoscan.run_due()
    assert sent == [f"brief[{autoscan.IDEAS_NEXT}]", "GRID"]
    assert pins == [(102, 7)] and store.d["ideas:pinned"] == "102" and rec == ["ok"]
