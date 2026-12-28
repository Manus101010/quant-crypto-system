"""Grid ideas (desk/grid_ideas.py): selection, plan text, failure isolation, grader. Offline."""
import datetime as dt
import json

import pandas as pd
import pytest

from desk import grid_ideas as gi
from guard import preflight as pf


class Store:
    def __init__(self):
        self.d = {}

    def get_state(self, k):
        return self.d.get(k)

    def set_state(self, k, v):
        self.d[k] = v

    def delete_state(self, k):
        self.d.pop(k, None)


@pytest.fixture
def store(monkeypatch):
    s = Store()
    monkeypatch.setattr(gi, "_db", lambda: s)
    gi._board_cache.clear()
    monkeypatch.setattr(gi, "_longs_ok", lambda: False)    # no network for the BTC gate
    return s


def row(base, side, state, score, pct, price, atr, mid, sar, hh12=None, up4=False, comp=0.55, why=""):
    return {"base": base, "side": side, "state": state, "score": score, "pct": pct, "price": price,
            "last": price, "atr": atr, "mid": mid, "sar": sar, "hh12": hh12 or price + 2 * atr,
            "ll12": price - 2 * atr, "up4": up4, "comp": comp, "why": why, "qv": 5e6}


def fake_board():
    return {"t": "2026-12-24T04:30", "rows": [
        row("ZEC", "gainer", "ROLLING OVER", 78, 38.2, 600.0, 12.0, 540.0, 628.0, hh12=640.0),
        row("RUN", "gainer", "STILL RUNNING", 60, 25.0, 2.0, 0.04, 1.9, 1.88,
            why="SAR under price, 14h without touching the midline, 2.5 ATR above it"),
        row("SKYAI1", "gainer", "STRETCHED UP", 34, 52.0, 0.9, 0.03, 0.7, 0.8),
        row("FOO", "gainer", "FADE AGAINST 4H", 0, 30.0, 3.0, 0.1, 2.5, 2.9, up4=True),
        row("XYZ", "loser", "STILL DUMPING", 66, -22.0, 1.0, 0.02, 1.06, 1.05,
            why="SAR above price, 16h without touching the midline, 3.0 ATR below it"),
        row("BAR", "loser", "TURNING UP", 55, -30.0, 0.5, 0.02, 0.6, 0.48),
        row("BAZ", "loser", "CHOP", 0, -12.0, 0.5, 0.02, 0.5, 0.52),
    ]}


def test_selection_by_state_and_score():
    sel = gi.select(fake_board(), longs_ok=False, investment=150, mmr=0.05)
    assert [(d["coin"], d["mode"]) for d in sel["ideas"]] == [("ZEC", "short"), ("XYZ", "short")]
    assert [r["base"] for r in sel["watch"]] == ["SKYAI1"]
    skipped = dict(sel["skips"])
    assert "FOO" in skipped and "BAR" in skipped and "RUN" in skipped and "BAZ" not in skipped
    sel = gi.select(fake_board(), longs_ok=True, investment=150, mmr=0.05)
    assert [d["coin"] for d in sel["ideas"]] == ["ZEC", "XYZ", "RUN"]
    assert sel["ideas"][2]["mode"] == "long"


def test_max_three_and_unknown_4h_skipped():
    b = fake_board()
    b["rows"] += [row(f"D{i}", "loser", "STILL DUMPING", 40 + i, -15.0, 1.0, 0.02, 1.06, 1.05) for i in range(4)]
    b["rows"][0]["up4"] = None                      # 4h unknown: no short into it
    sel = gi.select(b, longs_ok=True, investment=150, mmr=0.05)
    assert len(sel["ideas"]) == 3 and "ZEC" not in [d["coin"] for d in sel["ideas"]]
    assert sel["ideas"][0]["coin"] == "XYZ"


def test_dedupe_unless_state_changed():
    recent = {"ZEC": "ROLLING OVER", "XYZ": "STILL RUNNING"}
    sel = gi.select(fake_board(), longs_ok=False, recent=recent, investment=150, mmr=0.05)
    assert [d["coin"] for d in sel["ideas"]] == ["XYZ"]


def test_every_plan_passes_the_guard():
    sel = gi.select(fake_board(), longs_ok=True, investment=150, mmr=0.05)
    for d in sel["ideas"]:
        assert 3 <= d["leverage"] <= 5 and d["investment"] == 150
        v = pf.check_grid(d["mode"], d["lo"], d["hi"], d["grids"], d["leverage"], 150, d["stop"],
                          d["entry"], mmr=0.05)
        assert v.ok, v.failures
        if d["mode"] == "short":
            assert d["stop"] >= d["hi"] and d["liq"] > d["stop"]
        else:
            assert d["stop"] <= d["lo"] and d["liq"] < d["stop"]
        assert d["worst_loss"] <= 150 * 0.25 + 1e-6


def test_plan_text_is_enterable_and_short():
    sel = gi.select(fake_board(), longs_ok=False, investment=150, mmr=0.05)
    txt = gi.render(sel)
    assert "ZEC: Short grid" in txt and "Stop Loss <b>20%</b>" in txt and "x</b>" in txt
    assert "Futures Grid > Manual" in txt and "close within 3h" in txt
    assert "ran +38% today" in txt and "4h turned" in txt
    assert "Watch <b>SKYAI1</b>" in txt and txt.rstrip().endswith(gi.FOOTER)
    assert "lost" not in txt.lower() and "PF " not in txt
    assert gi.render({"ideas": [], "watch": sel["watch"], "skips": sel["skips"]}) == ""
    for d in sel["ideas"]:                         # TP strictly beyond the range edge, on the tick
        assert d["tp"] == pytest.approx(d["lo"] - d["tick"]) and d["stop"] > d["hi"]
        for k in ("lo", "hi", "stop", "tp"):
            assert abs(d[k] / d["tick"] - round(d[k] / d["tick"])) < 1e-6


def test_section_isolates_failures(store, monkeypatch):
    from desk import movers
    monkeypatch.setattr(movers, "board", lambda **k: (_ for _ in ()).throw(RuntimeError("MEXC 510")))
    assert gi.section() == ("", [])
    monkeypatch.setattr(gi, "size", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad")))
    txt, ideas = gi.section(board=fake_board())
    assert (txt, ideas) == ("", [])                # no idea left: no section, no lone skip lines


def test_section_records_only_after_send(store, monkeypatch):
    monkeypatch.setattr(gi, "_longs_ok", lambda: False)
    now = dt.datetime(2026, 12, 24, 4, 30)
    txt, ideas = gi.section(board=fake_board(), now=now)
    assert len(ideas) == 2 and gi.load_index() == []
    gi.record(ideas, "failed")
    assert gi.load_index() == []
    gi.record(ideas, "ok")
    assert [e["coin"] for e in gi.load_index()] == ["ZEC", "XYZ"]
    assert "SKYAI1" in json.loads(store.d[gi.WATCH_KEY])
    assert json.loads(store.d["grid_idea:20261224T0430:ZEC"])["stop"] > 600
    _, again = gi.section(board=fake_board(), now=now + dt.timedelta(hours=3))
    assert again == []                                     # same coins, same states, within 24h
    b = fake_board()
    b["rows"].append(row("NEW", "loser", "STILL DUMPING", 50, -18.0, 1.0, 0.02, 1.06, 1.05))
    txt, ideas = gi.section(board=b, now=now + dt.timedelta(hours=3))
    assert [d["coin"] for d in ideas] == ["NEW"] and "SKYAI1" not in txt   # watch line deduped too


def test_unreadable_index_is_never_overwritten(store, monkeypatch):
    store.d[gi.INDEX_KEY] = "{corrupt"
    txt, ideas = gi.section(board=fake_board(), now=dt.datetime(2026, 12, 24, 4, 30))
    assert ideas                                           # fail safe: still sends
    gi.record(ideas, "ok")
    assert store.d[gi.INDEX_KEY] == "{corrupt" and "grid_idea:20261224T0430:ZEC" in store.d
    assert gi.grade_due(now=dt.datetime(2026, 12, 25)) == 0 and store.d[gi.INDEX_KEY] == "{corrupt"
    assert gi.weekly_line(now=dt.datetime(2026, 12, 25)) == ""


def test_grid_only_unknown_send_has_no_open_notice(monkeypatch):
    import trade_digest as td
    from utils import telegram
    notices = []
    monkeypatch.setattr(telegram, "send_message", lambda m: notices.append(m))
    monkeypatch.setattr(td, "commit", lambda recs: None)
    assert td.deliver("GRID", [], send=lambda m: "unknown") == "unknown"
    assert notices == []


def test_autoscan_digest_sends_grid_even_when_it_fails(monkeypatch):
    from triggers import autoscan
    import trade_digest as td
    from desk import grid_ideas
    st = {}
    monkeypatch.setattr(autoscan.tdb, "get_state", st.get)
    monkeypatch.setattr(autoscan.tdb, "set_state", st.__setitem__)
    monkeypatch.setattr(autoscan.tdb, "delete_state", lambda k: st.pop(k, None))
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: (
        None if st.get("digest:15:30") else ("digest:15:30", dt.datetime(2026, 12, 17, 4, 30))))
    monkeypatch.setattr(autoscan, "_brief_due", lambda: None)
    monkeypatch.setattr(autoscan, "due", lambda: [])
    monkeypatch.setattr(td, "prepare", lambda: ("TRADES", []))
    sent, recorded = [], []
    monkeypatch.setattr(td, "deliver", lambda m, r: sent.append(m) or "ok")
    monkeypatch.setattr(autoscan, "_grid_section", autoscan._real_grid_section)
    monkeypatch.setattr(grid_ideas, "section", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    autoscan.run_due()
    assert sent == ["TRADES"]                              # grid broke, trades still went out
    order = []
    monkeypatch.setattr(td, "prepare", lambda: order.append("trades") or ("TRADES", []))
    monkeypatch.setattr(grid_ideas, "section", lambda: order.append("grid") or ("", []))
    st.clear()
    autoscan.run_due()
    assert order == ["grid", "trades"]                    # trade prices taken last, freshest
    st.clear()
    monkeypatch.setattr(grid_ideas, "section", lambda: ("GRID", [{"id": "x"}]))
    monkeypatch.setattr(grid_ideas, "record", lambda ideas, status: recorded.append(status))
    autoscan.run_due()
    assert sent[-1] == "TRADES\n\nGRID" and recorded == ["ok"]


def _bars(rows, start="2026-12-24 05:00"):
    idx = pd.date_range(start, periods=len(rows), freq="1h")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)


def _idea(**k):
    d = {"id": "20261224T0430:ZEC", "t": "2026-12-24T04:30", "coin": "ZEC", "state": "ROLLING OVER",
         "mode": "short", "lo": 540.0, "hi": 620.0, "grids": 20, "leverage": 3, "investment": 150.0,
         "stop": 622.0, "entry": 600.0, "max_hold_h": 3}
    d["worst_loss"] = pf.grid_worst_case("short", 540, 620, 20, 600, 150, 3, 622)["loss_at_stop"]
    d.update(k)
    return d


def test_grader_winner_and_stop():
    win = gi.simulate(_idea(), _bars([(600, 604, 590, 592), (592, 596, 570, 575),
                                      (575, 580, 560, 566), (566, 570, 560, 562)]))
    assert not win["stop_hit"] and win["pnl_r"] > 0 and win["best_r"] == pytest.approx(40 / 22, abs=0.01)
    loss = gi.simulate(_idea(), _bars([(600, 612, 598, 610), (610, 630, 605, 628)]))
    assert loss["stop_hit"] and loss["end_r"] == -1.0
    assert -1.15 <= loss["pnl_r"] < 0                     # about the planned worst case, not worse


def test_grade_due_and_weekly_line(store):
    d = _idea()
    store.set_state(f"grid_idea:{d['id']}", json.dumps(d))
    store.set_state(gi.INDEX_KEY, json.dumps([{k: d[k] for k in ("id", "t", "coin", "state")}]))
    calls = []
    df = _bars([(700, 700, 700, 700), (600, 604, 590, 592), (592, 596, 570, 575), (575, 580, 560, 566),
                (566, 570, 560, 562), (562, 563, 561, 562)], start="2026-12-24 04:00")   # 04:00 bar is pre send
    early = dt.datetime(2026, 12, 24, 6, 0)
    assert gi.grade_due(now=early, fetch=lambda c, n: calls.append(c) or df) == 0 and calls == []
    now = dt.datetime(2026, 12, 24, 9, 0)
    assert gi.grade_due(now=now, fetch=lambda c, n: calls.append(c) or df) == 1
    g = json.loads(store.d[f"grid_idea:{d['id']}"])["grade"]
    assert g["stop_hit"] is False and g["bars"] == 3      # pre send 700 high ignored, 3 bars exactly
    line = gi.weekly_line(now=now)
    assert line.startswith("<b>Grid ideas last 7 days:</b> 1 sent")
    assert "0% would have hit the stop" in line and "R" in line and "$" not in line
    assert gi.grade_due(now=now, fetch=lambda c, n: calls.append(c) or df) == 0 and calls == ["ZEC"]


def test_corrupt_blob_skipped_and_old_pruned(store):
    good, bad = _idea(), _idea(id="20261224T0430:BAD", coin="BAD")
    old = _idea(id="20261101T0430:OLD", coin="OLD", t="2026-11-01T04:30")
    store.set_state(f"grid_idea:{good['id']}", json.dumps(good))
    store.set_state(f"grid_idea:{bad['id']}", "{not json")
    store.set_state(f"grid_idea:{old['id']}", json.dumps(old))
    store.set_state(gi.INDEX_KEY, json.dumps([{k: d[k] for k in ("id", "t", "coin", "state")}
                                              for d in (old, bad, good)] + [{"id": "x", "t": "garbage"}]))
    df = _bars([(600, 604, 590, 592), (592, 596, 570, 575), (575, 580, 560, 566)])
    assert gi.grade_due(now=dt.datetime(2026, 12, 24, 9, 0), fetch=lambda c, n: df) == 1
    idx = {e["id"]: e for e in gi.load_index()}
    assert "20261101T0430:OLD" not in idx and f"grid_idea:{old['id']}" not in store.d
    assert idx[bad["id"]]["grade"] == {"no_data": True} and "pnl_r" in idx[good["id"]]["grade"]
    assert "2 sent" in gi.weekly_line(now=dt.datetime(2026, 12, 24, 9, 0))
