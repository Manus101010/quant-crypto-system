"""24 Dec 2026: the agent team (agents/). Each specialist's self check, every Sentinel rule,
Herald's text, Ledger's scorecard, team isolation and the scheduler wiring. Offline."""
import datetime as dt
import json

import pytest

from agents import herald, ledger, sentinel as S, team
from agents.base import GRID, TRADE, Idea, Market
from agents.specialists import (Dusk, Ricochet, Tailwind, Tipover, Undertow, Vesper, by_name,
                                for_label)
from skills import new_setups as NS

NOW = dt.datetime(2026, 12, 24, 4, 30)
COINS = {"ZEC", "XYZ", "RUN", "AAA", "BBB", "CCC", "DDD", "EEE"}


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
    """app_state in memory; no open book; nothing switched off; no telegram."""
    from triggers import db as tdb
    from desk import grid_ideas as gi
    from utils import telegram
    s = Store()
    for name in ("get_state", "set_state", "delete_state"):
        monkeypatch.setattr(tdb, name, getattr(s, name))
    monkeypatch.setattr(gi, "_db", lambda: s)
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: [])
    monkeypatch.setattr(tdb, "get_triggers", lambda status="active", limit=500: [])
    monkeypatch.setattr("triggers.scan.effective_deactivated", lambda: set())
    s.sent = []
    monkeypatch.setattr(telegram, "send_message", lambda m, **k: s.sent.append(m) or True)
    gi._board_cache.clear()
    return s


def row(i=1, coin="ZEC", label=NS.DIST, stop=110.0, fired=NOW - dt.timedelta(hours=4),
        target=None, **cond):
    c = {"quiet": True, "atr": 2.0, **cond}
    return {"id": i, "symbol": f"{coin}-USD", "setup_label": label, "direction": "short",
            "stop": stop, "target": target, "fired_at": fired.isoformat(),
            "condition_json": json.dumps(c), "composite": 80}


def market(pending=(), prices=None, board=None, longs_ok=False, **k):
    m = Market(NOW, prices=prices or {}, board=board or {"t": NOW.isoformat(timespec="minutes"), "rows": []},
               longs_ok=longs_ok, btc_trend="UP", bybit=COINS, **k)
    m._pending = list(pending)
    return m


def gboard():
    from tests.test_grid_ideas import fake_board
    b = fake_board()
    b["t"] = NOW.isoformat(timespec="minutes")
    return b


def trade(agent="Dusk", coin="ZEC", entry=100.0, stop=110.0, target=80.0, trail=7.0, **k):
    base = dict(agent=agent, coin=coin, side="short", kind=TRADE, entry=entry, stop=stop,
                target=target, trail=trail, max_hold=60, why="w", created_at=NOW.isoformat(),
                data_as_of=NOW.isoformat(), ref=k.pop("ref", 1))
    base.update(k)
    return Idea(**base)


def grid(agent="Undertow", coin="XYZ", side="short", entry=1.0, lo=0.9, hi=1.05, stop=1.06,
         lev=3, inv=50.0, worst=10.0, liq=1.5, score=60, **k):
    base = dict(agent=agent, coin=coin, side=side, kind=GRID, entry=entry, stop=stop, lo=lo,
                hi=hi, grids=10, leverage=lev, max_hold=3, max_hold_unit="hours", timeframe="1h",
                why="w", score=score, created_at=NOW.isoformat(), data_as_of=NOW.isoformat(),
                investment=inv, worst_loss=worst, liq=liq,
                payload={"entry": entry, "state": k.pop("state", "STILL DUMPING"), "coin": coin})
    base.update(k)
    return Idea(**base)


# ── specialists: harness and self checks ──────────────────────────────────────
def test_every_agent_has_one_job_and_a_research_reference():
    for a in by_name().values():
        assert a.job and a.research and a.stats and a.timeframes
    assert for_label(NS.DIST).name == "Dusk" and for_label(NS.DIST4).name == "Vesper"
    assert for_label(NS.FADE).name == "Ricochet" and for_label("Squeeze Breakout") is None


@pytest.mark.parametrize("agent", [Dusk(), Vesper(), Ricochet()])
def test_trade_agent_self_check(agent):
    m = market()
    good = trade(agent.name, target=80.0, trail=7.0)
    assert agent.self_check(good, m) == []
    assert any("above the entry" in r for r in agent.self_check(trade(agent.name, stop=95.0), m))
    assert any("outside 1% to 60%" in r for r in agent.self_check(trade(agent.name, stop=100.5), m))
    old = trade(agent.name, data_as_of=(NOW - dt.timedelta(hours=3)).isoformat())
    assert any("old" in r for r in agent.self_check(old, m))
    assert any("Bybit" in r for r in agent.self_check(trade(agent.name, coin="NOPE"), m))
    assert any("only finds shorts" in r for r in agent.self_check(trade(agent.name, side="long", stop=90), m))


def test_dusk_and_vesper_need_a_trail_ricochet_needs_1r_of_room():
    m = market()
    assert any("trailing" in r for r in Dusk().self_check(trade(trail=None), m))
    assert any("trailing" in r for r in Vesper().self_check(trade("Vesper", trail=None), m))
    assert any("1R of room" in r for r in Ricochet().self_check(trade("Ricochet", target=95.0, trail=None), m))


@pytest.mark.parametrize("agent,side", [(Undertow(), "short"), (Tipover(), "short"), (Tailwind(), "long")])
def test_grid_agent_self_check(agent, side):
    m = market()
    if side == "short":
        good = grid(agent.name, state=agent.state)
        bad = grid(agent.name, stop=1.04, state=agent.state)            # stop inside the range
    else:
        good = grid(agent.name, side="long", stop=0.89, lo=0.9, hi=1.2, liq=0.5, state=agent.state)
        bad = grid(agent.name, side="long", stop=0.95, lo=0.9, hi=1.2, state=agent.state)
    assert agent.self_check(good, m) == []
    assert agent.self_check(bad, m)
    stale = grid(agent.name, side=side, data_as_of=(NOW - dt.timedelta(hours=2)).isoformat(),
                 **({"stop": 0.89, "liq": 0.5, "hi": 1.2} if side == "long" else {}), state=agent.state)
    assert any("old" in r for r in agent.self_check(stale, m))


def test_detect_wraps_the_existing_rule_unchanged():
    from tests.test_ds4 import HIT, btc, coin
    import pandas as pd
    d = coin(2).loc[:HIT + pd.Timedelta(hours=4)]
    now = (HIT + pd.Timedelta(hours=4, minutes=5)).to_pydatetime()
    assert Vesper().detect(d, btc("UP"), now) == NS.latest_4h(d, btc("UP"), now)
    assert Vesper().detect(d, btc("UP"), now)["label"] == NS.DIST4


def test_trade_agents_hunt_their_own_setup_only():
    t1, t2, t3 = row(1, "ZEC"), row(2, "AAA", NS.DIST4, btc_trend="UP"), row(3, "BBB", NS.FADE, target=85.0)
    m = market([t1, t2, t3], prices={"ZEC-USD": 100.0, "AAA-USD": 100.0, "BBB-USD": 100.0})
    d, v, r = Dusk().hunt(m), Vesper().hunt(m), Ricochet().hunt(m)
    assert [(i.agent, i.coin) for i in d + v + r] == [("Dusk", "ZEC"), ("Vesper", "AAA"), ("Ricochet", "BBB")]
    import trade_digest as td
    assert d[0].payload["plan"] == td.plan_for(t1, 100.0)                # same plan as before
    assert v[0].regime == "UP" and v[0].timeframe == "4h"


def test_trade_agent_unplannable_signal_becomes_a_skip():
    m = market([row(1, "ZEC", stop=99.0)], prices={"ZEC-USD": 100.0})    # price through the stop
    assert Dusk().hunt(m) == [] and m.trade_skips == [(1, "ZEC", "Dusk")]


def test_grid_agents_split_the_board_by_state():
    m = market(board=gboard(), longs_ok=False)
    assert [i.coin for i in Undertow().hunt(m)] == ["XYZ"]
    assert [i.coin for i in Tipover().hunt(m)] == ["ZEC"]
    assert Tailwind().hunt(m) == []                                      # long gate shut
    m2 = market(board=gboard(), longs_ok=True)
    assert [(i.coin, i.side) for i in Tailwind().hunt(m2)] == [("RUN", "long")]


# ── Sentinel: each rule ───────────────────────────────────────────────────────
def review(ideas, m=None, **k):
    return S.Sentinel(**k).review(ideas, m or market(prices={f"{c}-USD": 100.0 for c in COINS}))


def reasons(rv, coin):
    return [r for i, rs in rv.blocked if i.coin == coin for r in rs]


def test_sentinel_approves_a_clean_trade_and_grid(store):
    rv = review([trade(), grid()])
    assert [i.coin for i in rv.approved] == ["ZEC", "XYZ"] and rv.blocked == []


def test_r3_schema(store):
    assert any("missing" in r for r in reasons(review([trade(why="")]), "ZEC"))
    assert any("missing" in r for r in reasons(review([grid(worst=None)]), "XYZ"))


def test_r4_trade_worst_case_and_liquidation(store, monkeypatch):
    assert reasons(review([trade()]), "ZEC") == []                          # sized by planned_position: fine
    monkeypatch.setattr("triggers.outcomes.planned_position", lambda e, s: {
        "leverage": 50, "margin": 50.0, "notional": 2500.0, "frac": 0.1, "risk_usd": 250.0, "worst_loss": 260.0})
    rs = reasons(review([trade()]), "ZEC")
    assert any("worst case" in r for r in rs) and any("liquidation" in r for r in rs)
    assert not S.is_transient(rs)


def test_r5_stop_side_and_band(store):
    assert any("stop below the entry" in r for r in reasons(review([trade(stop=95.0)]), "ZEC"))
    assert any("outside 1% to 60%" in r for r in reasons(review([trade(stop=170.0)]), "ZEC"))
    assert any("take profit above" in r for r in reasons(review([trade(target=105.0)]), "ZEC"))


def test_r6_grid_risk(store):
    assert any("worst case" in r for r in reasons(review([grid(worst=13.0)]), "XYZ"))   # 25% of $50
    assert any("liquidation" in r for r in reasons(review([grid(liq=1.055)]), "XYZ"))
    assert any("leverage" in r for r in reasons(review([grid(lev=6)]), "XYZ"))
    assert any("position margin" in r for r in reasons(review([grid(inv=500.0, worst=10.0)]), "XYZ"))


def test_r7_regime(store):
    assert any("BTC MIXED" in r for r in reasons(review([trade("Vesper", regime="MIXED")]), "ZEC"))
    long_grid = grid("Tailwind", side="long", stop=0.89, lo=0.9, hi=1.2, liq=0.5, state="STILL RUNNING")
    assert any("long gate" in r for r in reasons(review([long_grid]), "XYZ"))


def test_r8_stale(store):
    old = trade(data_as_of=(NOW - dt.timedelta(hours=5)).isoformat())
    assert any("old" in r for r in reasons(review([old]), "ZEC"))


def test_r9_basket_cap(store):
    t = row(1, "ZEC", basket_cap=True)
    assert any("basket cap" in r for r in reasons(review([trade(payload={"row": t})]), "ZEC"))


def test_r10_already_in_an_open_trade_or_armed(store, monkeypatch):
    from triggers import db as tdb
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: [
        {"id": 9, "symbol": "ZEC-USD", "taken": 1, "created_at": "2026-12-01"},
        {"id": 1, "symbol": "AAA-USD", "taken": 0, "created_at": "2026-12-24"}])   # the idea's own row
    monkeypatch.setattr(tdb, "get_triggers", lambda status="active", limit=500: [{"symbol": "XYZ-USD"}])
    rv = review([trade(), trade(coin="AAA", ref=1), grid()])
    assert any("open trade" in r for r in reasons(rv, "ZEC"))
    assert sorted(i.coin for i in rv.approved) == ["AAA", "XYZ"]    # paper triggers don't block a grid


def test_r10_grids_blocked_only_by_his_own_open_trades(store, monkeypatch):
    from triggers import db as tdb
    from agents import base
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: [
        {"id": 9, "symbol": "XYZ-USD", "taken": 0, "created_at": "2026-12-24"}])
    assert [i.coin for i in review([grid()]).approved] == ["XYZ"]      # a paper signal he never took
    monkeypatch.setattr(base, "_live_coins", lambda: {"XYZ-USD"})
    assert any("already have" in r for r in reasons(review([grid()]), "XYZ"))


def test_r11_one_idea_per_coin_by_priority(store):
    rv = review([grid("Tipover", coin="ZEC", state="ROLLING OVER", entry=100.0, lo=90, hi=105,
                      stop=106, liq=150), trade("Vesper", ref=2), trade("Dusk", ref=1)])
    assert [(i.agent, i.coin) for i in rv.approved] == [("Dusk", "ZEC")]
    assert any("Dusk has ZEC" in r for r in reasons(rv, "ZEC"))


def test_r12_repeat_grid_within_24h(store):
    from desk import grid_ideas as gi
    store.d[gi.INDEX_KEY] = json.dumps([{"id": "x", "t": (NOW - dt.timedelta(hours=3)).isoformat(),
                                         "coin": "XYZ", "state": "STILL DUMPING"}])
    assert any("already sent" in r for r in reasons(review([grid()]), "XYZ"))


def test_r13_caps(store, monkeypatch):
    coins = ["AAA", "BBB", "CCC", "DDD"]
    rv = review([trade(coin=c, ref=k) for k, c in enumerate(coins)])
    assert len(rv.approved) == 3 and any("cap" in r for r in reasons(rv, "DDD"))
    rv = review([trade("Vesper", coin=c, ref=k, regime="UP") for k, c in enumerate(coins[:3])])
    assert len(rv.approved) == 2 and any("Vesper" in r for r in reasons(rv, "CCC"))
    gs = [grid(coin=c, score=s) for c, s in zip(coins, (10, 40, 30, 20))]
    rv = review(gs)
    assert [i.coin for i in rv.approved] == ["BBB", "CCC", "DDD"]
    from triggers import db as tdb
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: [
        {"id": 100 + k, "symbol": f"Q{k}-USD", "taken": 1, "created_at": "2026-12-01"} for k in range(9)])
    rv = review([trade(coin="AAA", ref=1), trade(coin="BBB", ref=2)])
    assert len(rv.approved) == 1 and any("open positions" in r for r in reasons(rv, "BBB"))


def test_r14_bad_track_record_is_paper_only_never_switched_off(store):
    class L:
        def scorecards(self, now=None):
            return {"Dusk": {"last20": [-0.5] * 20}, "Undertow": {"last20": [-0.5] * 5}}
    rv = review([trade(), grid()], ledger=L())
    d = next(i for i in rv.approved if i.agent == "Dusk")
    u = next(i for i in rv.approved if i.agent == "Undertow")
    assert d.paper_only and "Paper only" in d.warnings[0]
    assert not u.paper_only                                              # too few graded to judge


def test_r1_switched_off_by_hand(store, monkeypatch):
    store.d[S.OFF_KEY] = json.dumps(["Undertow"])
    assert any("switched off" in r for r in reasons(review([grid()]), "XYZ"))
    monkeypatch.setattr("triggers.scan.effective_deactivated", lambda: {NS.DIST})
    assert any("switched off" in r for r in reasons(review([trade()]), "ZEC"))


def test_blocks_are_logged_and_stored(store):
    review([trade(stop=95.0)])
    audit = json.loads(store.d[f"sentinel:{NOW:%Y-%m-%d}"])
    assert audit["blocked_n"] == 1 and audit["blocked"][0]["agent"] == "Dusk"
    assert audit["blocked"][0]["reasons"]


def test_second_opinion_may_block_but_its_failure_never_does(store):
    rv = review([trade()], second_opinion=lambda i: "desk says no")
    assert rv.approved == [] and "second opinion" in reasons(rv, "ZEC")[0]
    rv = review([trade()], second_opinion=lambda i: 1 / 0)
    assert len(rv.approved) == 1


def test_arm_stage_blocks_bad_arms_and_fails_open(store, monkeypatch):
    rows = [{"ticker": "ZEC-USD", "setup_label": NS.DIST, "_plan": {"direction": "short", "entry": 100.0, "stop": 100.2}},
            {"ticker": "AAA-USD", "setup_label": NS.DIST, "_plan": {"direction": "short", "entry": 100.0, "stop": 110.0}},
            {"ticker": "BBB-USD", "setup_label": "Squeeze Breakout", "_plan": {"direction": "long"}}]
    kept = team.vet_arms(rows, NOW)
    assert [r["ticker"] for r in kept] == ["AAA-USD", "BBB-USD"] and rows[0]["_status"] == "sentinel"
    assert team.vet_ds4("AAA-USD", 100.0, 110.0, "UP", NOW) == []
    assert team.vet_ds4("AAA-USD", 100.0, 110.0, "MIXED", NOW)
    monkeypatch.setattr(S.Sentinel, "review", lambda *a, **k: 1 / 0)
    assert team.vet_arms(rows, NOW) == rows and team.vet_ds4("AAA-USD", 100.0, 99.0, "UP", NOW) == []


# ── Herald ────────────────────────────────────────────────────────────────────
def test_herald_names_the_agent_and_keeps_the_plan_records(store):
    t = row(1, "ZEC")
    m = market([t, row(2, "AAA", stop=99.0)], prices={"ZEC-USD": 100.0, "AAA-USD": 100.0}, board=gboard())
    c = team.compose(market=m)
    assert "🔴 <b>Dusk · Short ZEC</b>" in c.trades and "Trailing stop" in c.trades
    assert "Skipped (price already through the stop or target since the signal): AAA" in c.trades
    kinds = {(k, i) for k, i, _ in c.recs}
    assert ("plan", 1) in kinds and ("skip", 2) in kinds
    plan = json.loads(next(p for k, i, p in c.recs if k == "plan"))
    assert plan["entry"] == 100.0 and plan["max_hold"] == 60 and plan["at"] == NOW.isoformat()
    assert "Tipover · ZEC: Short grid" not in c.grid                     # Dusk owns ZEC this run
    assert "Undertow · XYZ: Short grid" in c.grid and c.grid_ideas[0]["agent"] == "Undertow"
    assert "Watch <b>SKYAI1</b>" in c.grid and "Skip:" in c.grid


def test_herald_lists_held_back_trades_and_marks_them_skipped(store):
    m = market([row(1, "ZEC", stop=110.0, basket_cap=True)], prices={"ZEC-USD": 100.0})
    c = team.compose(market=m)
    assert "Held back by Sentinel" in c.trades and ("skip", 1, None) in c.recs


def test_herald_text_matches_the_old_card_apart_from_the_agent_name(store):
    import trade_digest as td
    t = row(1, "ZEC")
    plan = td.plan_for(t, 100.0)
    assert td.card(t, plan, title="Dusk · Short ZEC").replace("Dusk · ", "") == td.card(t, plan)


# ── Ledger ────────────────────────────────────────────────────────────────────
def test_ledger_scorecard_and_weekly_lines():
    recs = [("Dusk", NOW - dt.timedelta(days=d), r) for d, r in ((1, 2.0), (2, -1.0), (3, 1.0), (20, -1.0))]
    recs += [("Undertow", NOW - dt.timedelta(days=1), 0.5)]
    cards = ledger.scorecards(NOW, recs)
    assert cards["Dusk"]["n"] == 4 and cards["Dusk"]["win_rate"] == 0.5
    assert cards["Dusk"]["avg_r"] == pytest.approx(0.25) and cards["Vesper"]["n"] == 0
    txt = ledger.weekly_lines(NOW, recs)
    assert "Dusk: 3 graded, win rate 67%, average +0.67R" in txt
    assert "Undertow: 1 graded" in txt and "$" not in txt and "Vesper" not in txt
    assert ledger.weekly_lines(NOW, []) == ""


def test_ledger_reads_trades_and_grids(store, monkeypatch):
    from triggers import db as tdb
    from desk import grid_ideas as gi
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: [
        {"id": 1, "setup_label": NS.DIST, "outcome": "trail", "r_multiple": 1.5, "exit_at": NOW.isoformat()},
        {"id": 2, "setup_label": NS.DIST, "outcome": "skipped", "r_multiple": None},
        {"id": 3, "setup_label": NS.DIST4, "outcome": "stop", "r_multiple": -1.0,
         "condition_json": json.dumps({"basket_cap": True})},
        {"id": 4, "setup_label": "Squeeze Breakout", "outcome": "stop", "r_multiple": -1.0}])
    store.d[gi.INDEX_KEY] = json.dumps([
        {"id": "a", "t": NOW.isoformat(), "coin": "XYZ", "state": "STILL DUMPING", "grade": {"pnl_r": 0.4}},
        {"id": "b", "t": NOW.isoformat(), "coin": "ZEC", "state": "ROLLING OVER", "agent": "Tipover",
         "grade": {"no_data": True}}])
    assert sorted((a, r) for a, _, r in ledger.records()) == [("Dusk", 1.5), ("Undertow", 0.4)]


# ── team: isolation and wiring ────────────────────────────────────────────────
def test_one_agent_failing_never_stops_the_others_and_notices_once_a_day(store, monkeypatch):
    monkeypatch.setattr(Undertow, "hunt", lambda self, m: 1 / 0)
    for _ in range(2):
        m = market([row(1, "ZEC")], prices={"ZEC-USD": 100.0}, board=gboard())
        c = team.compose(market=m)
        assert "Dusk · Short ZEC" in c.trades and "Undertow" not in c.grid
    assert len([x for x in store.sent if "Undertow failed" in x]) == 1


def test_board_failure_only_silences_the_grid_agents(store, monkeypatch):
    from desk import grid_ideas as gi
    monkeypatch.setattr(gi, "load_board", lambda now=None: (_ for _ in ()).throw(RuntimeError("MEXC 510")))
    m = Market(NOW, prices={"ZEC-USD": 100.0}, longs_ok=False, bybit=COINS)
    m._pending = [row(1, "ZEC")]
    c = team.compose(market=m)
    assert "Dusk · Short ZEC" in c.trades and c.grid == ""


def test_autoscan_uses_the_team_and_falls_back_if_it_fails(store, monkeypatch):
    from triggers import autoscan
    import trade_digest as td
    monkeypatch.setattr(autoscan, "_sections", autoscan._real_sections)
    monkeypatch.setattr(autoscan.tdb, "get_state", store.get_state)
    monkeypatch.setattr(autoscan.tdb, "set_state", store.set_state)
    monkeypatch.setattr(autoscan.tdb, "delete_state", store.delete_state)
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: (
        None if store.d.get("digest:15:30") else ("digest:15:30", dt.datetime(2026, 12, 17, 4, 30))))
    monkeypatch.setattr(autoscan, "_brief_due", lambda: None)
    monkeypatch.setattr(autoscan, "due", lambda: [])
    monkeypatch.setattr(autoscan, "_run_ds4", lambda now=None: False)
    sent, recorded = [], []
    monkeypatch.setattr(td, "deliver", lambda m, r: sent.append((m, r)) or "ok")
    from desk import grid_ideas
    monkeypatch.setattr(grid_ideas, "record", lambda ideas, status: recorded.append([d["agent"] for d in ideas]))
    monkeypatch.setattr(team, "compose", lambda header=None: herald.Composition(
        "TRADES", [("plan", 1, "{}")], "GRID", [{"agent": "Undertow"}]))
    autoscan.run_due()
    assert sent == [("TRADES\n\nGRID", [("plan", 1, "{}")])] and recorded == [["Undertow"]]
    store.d.clear()
    monkeypatch.setattr(team, "compose", lambda header=None: 1 / 0)
    monkeypatch.setattr(td, "prepare", lambda: ("OLD", []))
    autoscan.run_due()
    assert sent[-1][0] == "OLD" and any("old path" in x for x in store.sent)


def test_end_to_end_on_a_scratch_database(tmp_path, monkeypatch):
    """A real fired DS row in SQLite goes through the team once, then never again."""
    from triggers import db as tdb
    if tdb.get_state.__module__.endswith("supastore"):
        pytest.skip("Supabase configured")
    monkeypatch.setattr(tdb, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr("triggers.scan.effective_deactivated", lambda: set())
    import trade_digest as td
    tid = tdb.add_trigger(symbol="ZEC-USD", condition_type="enter_now_short", condition_value=100.0,
                          condition_json=json.dumps({"quiet": True, "atr": 2.0}), setup_label=NS.DIST,
                          setup_category="momentum", direction="short", timeframe="1d", ref_price=100.0,
                          entry=100.0, target=None, stop=110.0, rr=2.0, composite=80,
                          expires_at="2099-01-01", note="")
    tdb.mark_fired(tid, 100.0)
    now = dt.datetime.utcnow() + dt.timedelta(hours=4)
    mk = lambda: Market(now, prices={"ZEC-USD": 100.0}, board={"t": now.isoformat(), "rows": []},
                        longs_ok=False, bybit={"ZEC"})
    c = team.compose(market=mk())
    assert "Dusk · Short ZEC" in c.trades
    assert td.deliver(c.trades, c.recs, send=lambda m: "ok") == "ok"
    assert team.compose(market=mk()).trades == ""                       # sent once (PR #19)


# ── audit fixes: transient blocks retry, never skip ───────────────────────────
def test_open_positions_cap_holds_trades_for_the_next_slot_never_skips(store, monkeypatch):
    """Auditor case: 9 open trades you took, 4 valid DS signals. The old path sent 4 plans;
    the team sends 1 (cap 10) and must keep the other 3 pending, then offer them."""
    import trade_digest as td
    from triggers import db as tdb
    day1, day2 = NOW - dt.timedelta(hours=26), NOW - dt.timedelta(hours=3)
    sig = [row(1, "AAA", fired=day1), row(2, "BBB", fired=day1), row(3, "CCC", fired=day2), row(4, "DDD", fired=day2)]
    px = {f"{c}-USD": 100.0 for c in ("AAA", "BBB", "CCC", "DDD")}
    monkeypatch.setattr(td, "pending", lambda now=None: list(sig))
    old, old_recs = td.prepare(NOW, prices=px)
    assert sum(1 for r in old_recs if r[0] == "plan") == 4
    open9 = [{"id": 100 + k, "symbol": f"Q{k}-USD", "taken": 1, "created_at": "2026-12-01"} for k in range(9)]
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: open9)
    c = team.compose(market=market(sig, prices=px))
    assert [i for k, i, _ in c.recs if k == "plan"] == [1]
    assert not any(k == "skip" for k, _, _ in c.recs)                         # nothing skipped for good
    assert c.trades.count("will retry") == 3
    rest = sig[1:]
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: open9 + [
        {"id": 1, "symbol": "AAA-USD", "taken": 1, "created_at": "2026-12-23"}])   # he took AAA: book full
    c2 = team.compose(market=market(rest, prices=px))                         # held again, line not repeated
    assert c2.recs == [] and "will retry" not in c2.trades
    monkeypatch.setattr(tdb, "get_fired_trades", lambda open_only=False: open9[:5])
    c3 = team.compose(market=market(rest, prices=px))                         # slots freed: offered
    assert sorted(i for k, i, _ in c3.recs if k == "plan") == [2, 3, 4]


def test_no_live_price_is_retried_not_skipped(store):
    m = market([row(1, "ZEC")], prices={})
    c = team.compose(market=m)
    assert c.recs == [] and m.unpriced == [(1, "ZEC", "Dusk")]


def test_permanent_block_is_skipped_once_and_for_all(store):
    c = team.compose(market=market([row(1, "ZEC", basket_cap=True)], prices={"ZEC-USD": 100.0}))
    assert ("skip", 1, None) in c.recs and "will retry" not in c.trades
    assert S.is_transient(["cap: 10 open positions"]) and S.is_transient(["check failed (KeyError)"])
    assert not S.is_transient(["cap: 10 open positions", "self check: stop below the entry"])


# ── run_due through the REAL team (only the network is stubbed) ───────────────
@pytest.fixture
def live_db(tmp_path, monkeypatch):
    from triggers import db as tdb
    if tdb.get_state.__module__.endswith("supastore"):
        pytest.skip("Supabase configured")
    monkeypatch.setattr(tdb, "DB_PATH", tmp_path / "t.db")
    import pandas as pd
    from desk import grid_ideas as gi
    from triggers import autoscan
    from utils import exchange as X, telegram
    monkeypatch.setattr(autoscan, "_sections", autoscan._real_sections)
    monkeypatch.setattr("triggers.scan.effective_deactivated", lambda: set())
    # network stubs: candles, the movers board, the long gate, the Bybit list, Telegram
    def ohlcv(symbol, timeframe="1h", limit=3, exchange=None, **k):
        idx = pd.date_range(end=pd.Timestamp.utcnow().floor("h").tz_localize(None), periods=limit, freq="1h")
        return pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1.0}, index=idx)
    monkeypatch.setattr(X, "get_ohlcv", ohlcv)
    def board(now=None):
        b = gboard()
        b["t"] = dt.datetime.utcnow().isoformat(timespec="minutes")
        return b, ""
    monkeypatch.setattr(gi, "load_board", board)
    monkeypatch.setattr(gi, "_longs_ok", lambda: False)
    monkeypatch.setattr(gi, "bybit_universe", lambda: COINS)
    monkeypatch.setattr(autoscan, "_ds4_before_message", lambda *a, **k: None)
    monkeypatch.setattr(autoscan, "_run_ds4", lambda now=None: False)
    monkeypatch.setattr(autoscan, "due", lambda now=None: [])
    sent = []
    monkeypatch.setattr(telegram, "is_configured", lambda: True)
    monkeypatch.setattr(telegram, "send_message_status", lambda m: sent.append(m) or "ok")
    monkeypatch.setattr(telegram, "send_message", lambda m, **k: sent.append(m) or True)
    tid = tdb.add_trigger(symbol="ZEC-USD", condition_type="enter_now_short", condition_value=100.0,
                          condition_json=json.dumps({"quiet": True, "atr": 2.0}), setup_label=NS.DIST,
                          setup_category="momentum", direction="short", timeframe="1d", ref_price=100.0,
                          entry=100.0, target=None, stop=110.0, rr=2.0, composite=80,
                          expires_at="2099-01-01", note="")
    tdb.mark_fired(tid, 100.0)
    return tdb, autoscan, sent, tid


def test_run_due_330pm_digest_through_the_real_team(live_db, monkeypatch):
    tdb, autoscan, sent, tid = live_db
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: (
        None if tdb.get_state("digest:15:30") else ("digest:15:30", dt.datetime(2026, 12, 17, 4, 30))))
    monkeypatch.setattr(autoscan, "_brief_due", lambda now=None: None)
    autoscan.run_due()
    msgs = [m for m in sent if "Today's trades" in m]
    assert len(msgs) == 1 and "Dusk · Short ZEC" in msgs[0] and "Undertow · XYZ: Short grid" in msgs[0]
    assert tdb.get_state(f"plan:{tid}") and tdb.get_state("grid_ideas:index")
    autoscan.run_due()                                                        # same slot: never twice
    assert len([m for m in sent if "Today's trades" in m]) == 1


def test_run_due_7am_brief_through_the_real_team(live_db, monkeypatch):
    tdb, autoscan, sent, tid = live_db
    import morning_brief
    for name in ("_btc_line", "_movers_short", "_results_line", "_week_short", "_universe_warning", "_new_trades"):
        monkeypatch.setattr(morning_brief, name, lambda *a, **k: "")         # their own market fetches
    monkeypatch.setattr(autoscan, "_digest_due", lambda now=None: None)
    monkeypatch.setattr(autoscan, "_brief_due", lambda now=None: (
        None if tdb.get_state("brief:daily") else dt.datetime(2026, 12, 17, 20, 0)))
    autoscan.run_due()
    briefs = [m for m in sent if "New trades" in m]
    assert len(briefs) == 1 and "Dusk · Short ZEC" in briefs[0] and autoscan.IDEAS_NEXT in briefs[0]
    assert "Undertow · XYZ" in sent[-1] and "TRADE IDEAS" in sent[-1]           # their own message
    assert tdb.get_state(f"plan:{tid}")


def test_tailwind_bounce_long_grids_capped_at_3x(monkeypatch):
    """24 Dec 2026: long grids run in a BTC 4h bounce (full gate shut), max 3x."""
    from desk import grid_ideas
    monkeypatch.setattr(grid_ideas, "_btc4_up", lambda: False)
    assert Tailwind().hunt(market(board=gboard(), longs_ok=False)) == []      # no bounce: none
    monkeypatch.setattr(grid_ideas, "_btc4_up", lambda: True)
    m = market(board=gboard(), longs_ok=False)
    ideas = Tailwind().hunt(m)
    assert [(i.coin, i.side) for i in ideas] == [("RUN", "long")]
    assert all(i.leverage == 3 for i in ideas)
    rv = S.Sentinel().review(ideas, m)
    assert [i.coin for i in rv.approved] == ["RUN"]


def test_sentinel_blocks_bounce_long_grid_above_3x(monkeypatch):
    from desk import grid_ideas
    monkeypatch.setattr(grid_ideas, "_btc4_up", lambda: True)
    m = market(board=gboard(), longs_ok=False)
    ideas = Tailwind().hunt(m)
    for i in ideas:
        i.leverage = 5
    rv = S.Sentinel().review(ideas, m)
    assert not rv.approved and any("above 3x" in " ".join(r) for _, r in rv.blocked)
