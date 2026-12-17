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
