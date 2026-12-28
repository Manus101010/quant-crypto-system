"""
Grid ideas: the trader's own setups, sent at every message slot (7am brief, 3:30pm, 7pm Sydney).

How he actually trades (Dec 2026): short lived Bybit FUTURES GRID bots on hot, volatile
coins, held 1 to 3 hours, closed by hand. His read: overextended coins mean revert or roll
over, and coins that are dumping keep dumping. This module turns the movers board
(desk/movers.py) into ready to enter Bybit futures grid plans for the clean states:

  gainer ROLLING OVER with the 4h turned  -> short grid (mean reversion)
  gainer STRETCHED UP                      -> watch line only (wait for the roll over)
  loser  STILL DUMPING                     -> short grid (continuation)
  gainer STILL RUNNING                     -> long grid, only while the long gate is open
  FADE AGAINST 4H, TURNING UP              -> one short "skip" line

At most MAX_IDEAS per message, best score first, never the same coin twice in 24h unless
its state changed. With no idea the section is empty (no message of its own); watch and
skip lines only ride along with at least one idea, and watch lines are deduped for 24h too. Geometry is sized against his rules with guard.check_grid (stop
required and beyond the range edge, worst case loss <= 25% of the margin, liquidation at
least 2x further than the stop, leverage 3x to 5x).

These are NOT backtest proven. Every sent idea is stored (app_state grid_idea:<id>, plus
the grid_ideas:index list) and graded from 1h candles after its max hold: did the stop hit
first, best move in the grid's favour in R (1R = entry to stop), and a simple grid P&L
estimate in R (1R = the plan's worst case loss at the stop). Results are R and rates only.

Signal only: nothing here places an order.
"""
from __future__ import annotations

import datetime as dt
import json
import math

from utils.logger import get_logger

log = get_logger(__name__)

MAX_IDEAS = 3
MAX_WATCH = 2
BOARD_N = 15                           # top 15 gainers and losers: on quiet days the top 5 are all chop
MAX_HOLD_H = 3
DEDUPE_H = 24
LEVERAGES = (5, 4, 3)                  # his rule: at least 3x; capped at 5x here
SCALES = (1.0, 0.8, 0.65, 0.5, 0.35)   # stop side distance, tightened until the guard passes
INDEX_KEY = "grid_ideas:index"
WATCH_KEY = "grid_ideas:watch"         # {coin: time} of watch lines sent, for the 24h dedupe
KEEP_DAYS = 30                         # grid_idea:<id> blobs older than this are pruned
INDEX_MAX = 300
MAKER_FEE = 0.0002
TAKER_FEE = 0.00055
BOARD_TTL_S = 900                      # reuse a board this fresh (failed send retries, MEXC limits)
_board_cache: dict = {}
FOOTER = ("Open one? I spot new bots myself: tell me the coin when I ask and Overwatch takes over.\n"
          "<i>Your style of trade, about break even in testing. Every idea is graded in R.</i>")
HOW = "Bybit app: Trade > Trading Bots > Futures Grid > Manual, Arithmetic."


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _p(x) -> str:
    from desk.botplan import _p as fmt
    return fmt(float(x))


def _db():
    from triggers import db
    return db


# ── inputs ────────────────────────────────────────────────────────────────────
def bybit_universe() -> set | None:
    """Bases listed on Bybit perps (data/bybit_perps.json), or None if the list is missing."""
    try:
        from config import ROOT_DIR
        d = json.loads((ROOT_DIR / "data" / "bybit_perps.json").read_text())
        return {s.replace("-USD", "") for s in d["symbols"]}
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: Bybit list unavailable (%s)", exc)
        return None


def _longs_ok() -> bool:
    try:
        from utils.breadth import long_gate
        return bool(long_gate()[0])
    except Exception:                             # noqa: BLE001
        return False                              # fail closed: no long grids


def _btc4_up() -> bool:
    """BTC's 4h SAR under price on the last closed 4h bar (short term uptrend). Fails closed."""
    try:
        from utils.exchange import get_ohlcv
        from desk.movers import sar4_up
        return bool(sar4_up(get_ohlcv("BTC-USD", "4h", 60, exchange="mexc")))
    except Exception:                             # noqa: BLE001
        return False


BOUNCE_LEVERAGES = (3,)


def _investment() -> float:
    try:
        from config import POSITION_MARGIN_USD
        return float(POSITION_MARGIN_USD)
    except Exception:                             # noqa: BLE001
        return 150.0


def _mmr() -> float:
    try:
        from config import GUARD_SMALLCAP_MMR
        return float(GUARD_SMALLCAP_MMR)
    except Exception:                             # noqa: BLE001
        return 0.05


# ── index of sent ideas (dedupe + weekly stats) ───────────────────────────────
def load_index() -> list[dict] | None:
    """[] when nothing is stored yet; None when a stored value can't be read or parsed
    (callers must then NOT write the index, or the history would be wiped)."""
    try:
        raw = _db().get_state(INDEX_KEY)
    except Exception as exc:                      # noqa: BLE001
        log.error("grid ideas: index read failed (%s)", exc)
        return None
    if not raw:
        return []
    try:
        idx = json.loads(raw)
        if not isinstance(idx, list):
            raise ValueError("not a list")
        return idx
    except Exception as exc:                      # noqa: BLE001
        log.error("grid ideas: index unparseable, not overwriting it (%s)", exc)
        return None


def _load_watch() -> dict | None:
    try:
        raw = _db().get_state(WATCH_KEY)
        w = json.loads(raw) if raw else {}
        return w if isinstance(w, dict) else None
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: watch list unreadable (%s)", exc)
        return None


def _save_index(idx: list[dict]) -> None:
    _db().set_state(INDEX_KEY, json.dumps(idx[-INDEX_MAX:]))


def _recent(idx: list[dict] | None, now: dt.datetime) -> dict:
    """{coin: last state sent} within DEDUPE_H. Unreadable index: fail safe (send)."""
    out = {}
    for e in idx or []:
        try:
            if now - dt.datetime.fromisoformat(e["t"]) < dt.timedelta(hours=DEDUPE_H):
                out[e["coin"]] = e["state"]
        except (KeyError, ValueError, TypeError):
            continue
    return out


# ── sizing ────────────────────────────────────────────────────────────────────
def tick_for(px: float) -> float:
    """Price step for the displayed levels: 5 significant digits (what _p prints), the
    nearest we can get to the Bybit tick without the live instrument table."""
    return 10.0 ** (math.floor(math.log10(px)) - 4)


def size(row: dict, mode: str, investment: float, mmr: float, leverages=LEVERAGES) -> dict | None:
    """Keeps the structural stop (just beyond the run's high, or the SAR/midline) where
    possible and takes the HIGHEST leverage in 5x..3x that passes guard.check_grid at
    that range; only if no leverage passes is the stop side tightened (SCALES) and
    5x..3x tried again. Levels are rounded to the tick and checked as displayed.
    None if no range fits his rules (too volatile right now)."""
    from guard import preflight as pf
    px = float(row.get("last") or row["price"])
    if not px > 0:
        return None
    tick = tick_for(px)
    a, mid, sar = float(row["atr"]), float(row["mid"]), float(row["sar"])
    if not (px > 0 and a > 0 and math.isfinite(a)):
        return None
    short = mode == "short"
    if short:
        if row["state"] == "ROLLING OVER":      # stop just above the run's high, aim at the midline
            edge, far = float(row["hh12"]) * 1.002, min(mid - 0.5 * a, px - 3 * a)
        else:                                   # continuation: stop above the SAR or midline
            edge, far = max(sar, mid) + 0.25 * a, px - 6 * a
        near = min(max(edge - px, 1.0 * a), 6.0 * a)
        lo_far = max(far, px * 0.5)
    else:
        edge = min(sar, mid) - 0.25 * a
        near = min(max(px - edge, 1.0 * a), 6.0 * a)
        hi_far = px + 6 * a
    for s in SCALES:
        d = near * s
        rt = pf.round_tick
        if short:
            hi, lo = rt(px + d, tick, "up"), rt(lo_far, tick, "down")
            stop = rt(hi * 1.003, tick, "up")   # Bybit only takes a stop beyond the range top
            tp = rt(lo - tick, tick, "down")    # strictly beyond the range bottom
        else:
            lo, hi = rt(px - d, tick, "down"), rt(hi_far, tick, "up")
            stop = rt(lo * 0.997, tick, "down")
            tp = rt(hi + tick, tick, "up")
        if not (0 < tp and 0 < lo < px < hi):
            continue
        grids = int(min(50, max(6, round((hi - lo) / max(px * 0.005, 0.4 * a)))))
        for lev in leverages:
            v = pf.check_grid(mode, lo, hi, grids, lev, investment, stop, px, mmr=mmr, tick=tick)
            if v.ok:
                m = v.metrics
                return {"mode": mode, "lo": lo, "hi": hi, "grids": grids, "leverage": lev,
                        "investment": investment, "stop": stop, "entry": px,
                        "tp": tp, "tick": tick, "max_hold_h": MAX_HOLD_H,
                        "worst_loss": m.get("loss_at_stop"), "liq": m.get("liq_full"),
                        "tightened": s < 1.0}
    return None


def _why(r: dict) -> str:
    pct = f"{r['pct']:+.0f}% today"
    comp = r.get("comp")
    if r["state"] == "ROLLING OVER":
        bars = f"1h bars shrinking ({comp:.0%} of the run's size)" if comp is not None else "1h bars shrinking"
        return f"ran {pct}, {bars}, SAR flipped down, 4h turned"
    if r["state"] == "STILL DUMPING":
        return f"{pct}, still dumping: {r.get('why') or 'SAR above price, below the midline'}"
    if r["state"] == "STILL RUNNING":
        return f"{pct}, still running: {r.get('why') or 'SAR under price'}"
    return r.get("why") or ""


# ── selection ─────────────────────────────────────────────────────────────────
# Which specialist owns each grid state (agents/: Tipover, Undertow, Tailwind).
AGENT_BY_STATE = {"ROLLING OVER": "Tipover", "STILL DUMPING": "Undertow", "STILL RUNNING": "Tailwind"}


def classify(b: dict, *, longs_ok: bool) -> tuple[list, list, list]:
    """(candidates [(row, mode)], watch rows, skips [(coin, why)]) from a movers board,
    in board order. Pure: no sizing, no dedupe."""
    cands, watch, skips = [], [], []
    for r in b.get("rows", []):
        st = r.get("state")
        if st == "ROLLING OVER" and r.get("side") == "gainer":
            if r.get("up4") is False:
                cands.append((r, "short"))
            else:
                skips.append((r["base"], "4h not confirmed as turned"))
        elif st == "STILL DUMPING" and r.get("side") == "loser":
            cands.append((r, "short"))
        elif st == "STILL RUNNING" and r.get("side") == "gainer":
            if longs_ok:
                cands.append((r, "long"))
            else:
                skips.append((r["base"], "still running, long gate shut"))
        elif st == "STRETCHED UP":
            watch.append(r)
        elif st == "FADE AGAINST 4H":
            skips.append((r["base"], "fading a rising 4h"))
        elif st == "TURNING UP":
            skips.append((r["base"], "bounce long"))
    return cands, watch, skips


SIZE_FAIL = "no range fits your 25% rule at 3x"


def plan_idea(r: dict, mode: str, investment: float, mmr: float, leverages=LEVERAGES) -> dict | None:
    """The sized idea for one candidate row, or None if no range fits (or sizing fails)."""
    try:
        plan = size(r, mode, investment, mmr, leverages)
    except Exception as exc:                    # noqa: BLE001
        log.warning("grid ideas: sizing %s failed (%s)", r.get("base"), exc)
        plan = None
    if not plan:
        return None
    return {"coin": r["base"], "state": r["state"], "score": r.get("score") or 0,
            "pct": r.get("pct"), "why": _why(r), **plan}


def select(b: dict, *, longs_ok: bool, recent: dict | None = None,
           investment: float | None = None, mmr: float | None = None) -> dict:
    """{ideas, watch, skips} from a movers board. Pure apart from the guard maths."""
    recent = recent or {}
    investment = investment if investment is not None else _investment()
    mmr = mmr if mmr is not None else _mmr()
    cands, watch, skips = classify(b, longs_ok=longs_ok)
    cands.sort(key=lambda x: -(x[0].get("score") or 0))
    ideas = []
    for r, mode in cands:
        if len(ideas) >= MAX_IDEAS:
            break
        if recent.get(r["base"]) == r["state"]:
            continue                            # same coin, same state, already sent in 24h
        idea = plan_idea(r, mode, investment, mmr)
        if not idea:
            skips.append((r["base"], SIZE_FAIL))
            continue
        ideas.append(idea)
    watch.sort(key=lambda r: -(r.get("pct") or 0))
    return {"ideas": ideas, "watch": watch[:MAX_WATCH], "skips": skips}


# ── text ──────────────────────────────────────────────────────────────────────
def idea_text(i: int, d: dict) -> str:
    side = "Short" if d["mode"] == "short" else "Long"
    icon = "🔻" if d["mode"] == "short" else "🚀"
    who = f"{d['agent']} · " if d.get("agent") else ""
    lines = [
        f"{i}. {icon} <b>{who}{d['coin']}: {side} grid</b> (score {d['score']})",
        f"Range <b>{_p(d['lo'])}</b> to <b>{_p(d['hi'])}</b> · <b>{d['grids']} grids</b> · <b>{d['leverage']}x</b> · <b>${d['investment']:,.0f}</b>",
        f"Stop Loss <b>20%</b> (unit %) · Idea is wrong past {_p(d['stop'])} · TP {_p(d['tp'])}, or close within {d['max_hold_h']}h",
        f"Why: {d['why']}.",
    ]
    lines += [n for n in d.get("_notes", ()) if n]
    return "\n".join(lines)


def render(sel: dict, note: str = "") -> str:
    """"" with no idea: watch and skip lines never make a message on their own."""
    if not sel["ideas"]:
        return ""
    out = [f"🎯 <b>TRADE IDEAS</b> ({len(sel['ideas'])} grids, your setups)", HOW, "",
           "\n\n".join(idea_text(i + 1, d) for i, d in enumerate(sel["ideas"])), ""]
    for r in sel["watch"]:
        out.append(f"⏳ Watch <b>{r['base']}</b> {r['pct']:+.0f}%: stretched up, wait for the roll over.")
    if sel["skips"]:
        out.append("Skip: " + ", ".join(f"{c} ({why})" for c, why in sel["skips"][:5]))
    if note:
        out.append(note)
    out.append(FOOTER)
    return "\n".join(out)


def quiet_text(board: dict | None, reasons=()) -> str:
    """What to say when a message slot has no idea, so silence never looks like a fault."""
    if not board or not board.get("rows"):
        return "🔎 <b>No ideas right now.</b> I couldn't read the market, so check it yourself this time."
    seen = board.get("seen") or len(board["rows"])
    out = [f"🔎 <b>No ideas right now.</b> I read {seen} {board.get('venue') or 'MEXC'} coins and none fits your setups."]
    ran = [r for r in board["rows"] if r["side"] == "gainer" and r["state"] in ("STRETCHED UP", "FADE AGAINST 4H")]
    for r in sorted(ran, key=lambda r: -r["pct"])[:2]:
        out.append(f"⏳ Closest: <b>{r['base']}</b> {r['pct']:+.0f}%, " + (
            "stretched but not rolling over yet." if r["state"] == "STRETCHED UP" else
            "rolling over on the 1h, but the 4h is still rising."))
    out += [f"✋ {x}" for x in list(reasons)[:2]]
    out.append("Send <b>ideas</b> any time and I'll look again.")
    return "\n".join(out)


def section(board: dict | None = None, *, now: dt.datetime | None = None) -> tuple[str, list]:
    """(text, ideas). Never raises: on any failure returns ("", []) and logs, so the
    message still goes out without the grid section. Ideas are NOT saved here: call
    record() once the message has gone out."""
    now = now or _now()
    try:
        grade_due(now=now)
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: grading failed (%s)", exc)
    try:
        note = ""
        if board is None:
            board, note = load_board(now)
        sel = select(board, longs_ok=_longs_ok(), recent=_recent(load_index(), now))
        return finalize(sel, now, note)
    except Exception as exc:                      # noqa: BLE001
        log.error("grid ideas: section failed, sending without it (%s)", exc)
        return "", []


def load_board(now: dt.datetime | None = None) -> tuple[dict, str]:
    """(movers board, note) for the Bybit universe, reusing a board under BOARD_TTL_S old.
    Raises on a board failure (callers isolate it)."""
    now = now or _now()
    note = ""
    from desk import bybit_board, movers
    try:
        return bybit_board.board(BOARD_N), ""
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: Bybit feed unavailable, using MEXC (%s)", exc)
        note = "⚠️ Bybit's feed is down, so these used MEXC prices. Check the levels on Bybit."
    uni = bybit_universe()
    if uni is None:
        note = "⚠️ Bybit coin list missing: check each coin is on Bybit before entering."
    hit = _board_cache.get("b")
    if hit and (now - hit[0]).total_seconds() < BOARD_TTL_S:
        return hit[1], note
    board = movers.board(BOARD_N, universe=uni, store_prefix="movers_grid")
    _board_cache["b"] = (now, board)
    return board, note


def finalize(sel: dict, now: dt.datetime, note: str = "") -> tuple[str, list]:
    """Watch line dedupe, ids and stamps, then the text. ("", []) with no idea."""
    if not sel["ideas"]:
        return "", []
    seen = _load_watch() or {}
    fresh = []
    for r in sel["watch"]:
        try:
            if now - dt.datetime.fromisoformat(seen[r["base"]]) < dt.timedelta(hours=DEDUPE_H):
                continue
        except (KeyError, ValueError, TypeError):
            pass
        fresh.append(r)
    sel["watch"] = fresh
    stamp = now.isoformat(timespec="minutes")
    for d in sel["ideas"]:
        d["t"] = stamp
        d["id"] = f"{now:%Y%m%dT%H%M}:{d['coin']}"
    # the watch coins ride on the first idea so record() can dedupe them once sent
    sel["ideas"][0]["_watch"] = [r["base"] for r in fresh]
    return render(sel, note), sel["ideas"]


def record(ideas: list[dict], status: str = "ok") -> None:
    """Save sent ideas for dedupe and grading. Only when the message went out (or may
    have): a definite failure is retried next poll and rebuilt fresh. Never raises."""
    if not ideas or status not in ("ok", "unknown"):
        return
    try:
        db = _db()
        watch = [c for d in ideas for c in d.get("_watch", [])]
        for d in ideas:
            blob = {k: v for k, v in d.items() if not k.startswith("_")}
            db.set_state(f"grid_idea:{d['id']}", json.dumps(blob, default=float))
        idx = load_index()
        if idx is None:
            log.error("grid ideas: index unreadable, sent ideas saved as blobs only (not indexed)")
        else:
            idx += [{"id": d["id"], "t": d["t"], "coin": d["coin"], "state": d["state"],
                     "agent": d.get("agent") or AGENT_BY_STATE.get(d["state"])} for d in ideas]
            _save_index(idx)
        if watch:
            w = _load_watch()
            if w is not None:
                w.update({c: ideas[0]["t"] for c in watch})
                db.set_state(WATCH_KEY, json.dumps(w))
    except Exception as exc:                      # noqa: BLE001
        log.error("grid ideas: could not record sent ideas (%s)", exc)


# ── grading ───────────────────────────────────────────────────────────────────
def simulate(d: dict, bars) -> dict:
    """Grade one idea on its 1h bars (DataFrame open/high/low/close: the max hold bars
    from the first bar opening at or after the send). The path starts at the entry price. Adverse extreme is walked first in each
    bar, so the estimate is conservative."""
    mode, lo, hi, n = d["mode"], float(d["lo"]), float(d["hi"]), int(d["grids"])
    entry, stop = float(d["entry"]), float(d["stop"])
    short = mode == "short"
    step = (hi - lo) / n
    lines = [lo + step * k for k in range(n + 1)]
    from guard.preflight import grid_fill_prices
    fills0 = grid_fill_prices(mode, lo, hi, n, entry)
    q = float(d["investment"]) * float(d["leverage"]) / sum(fills0)
    # cell k: (lines[k], lines[k+1]); fill = entry price for cells opened at launch
    if short:
        fill = [entry if lines[k + 1] <= entry else None for k in range(n)]
    else:
        fill = [entry if lines[k] >= entry else None for k in range(n)]
    realised, fees = 0.0, sum(q * f * MAKER_FEE for f in fill if f)
    R = abs(entry - stop)
    best, stopped, last = 0.0, False, entry
    path = []
    for o, h, l, c in zip(bars["open"], bars["high"], bars["low"], bars["close"]):
        o = float(o)
        path += [o, float(h), float(l), float(c)] if short else [o, float(l), float(h), float(c)]
    prev = entry
    for p in path:
        if short and p >= stop or (not short and p <= stop):
            p, stopped = stop, True
        if short:
            if p > prev:                        # rising: sell cells whose top line is crossed
                for k in range(n):
                    if fill[k] is None and prev < lines[k + 1] <= p:
                        fill[k] = lines[k + 1]
                        fees += q * fill[k] * MAKER_FEE
            elif p < prev:                      # falling: buy back cells at their bottom line
                for k in range(n):
                    if fill[k] is not None and p <= lines[k] < prev:
                        realised += q * (fill[k] - lines[k])
                        fees += q * lines[k] * MAKER_FEE
                        fill[k] = None
            best = max(best, (entry - p) / R)
        else:
            if p < prev:
                for k in range(n):
                    if fill[k] is None and p <= lines[k] < prev:
                        fill[k] = lines[k]
                        fees += q * fill[k] * MAKER_FEE
            elif p > prev:
                for k in range(n):
                    if fill[k] is not None and prev < lines[k + 1] <= p:
                        realised += q * (lines[k + 1] - fill[k])
                        fees += q * lines[k + 1] * MAKER_FEE
                        fill[k] = None
            best = max(best, (p - entry) / R)
        prev = last = p
        if stopped:
            break
    open_pnl = sum(q * ((f - last) if short else (last - f)) for f in fill if f is not None)
    fees += sum(q * last * TAKER_FEE for f in fill if f is not None)
    pnl = realised + open_pnl - fees
    move_r = ((entry - last) if short else (last - entry)) / R
    wl = d.get("worst_loss") or None
    return {"stop_hit": stopped, "best_r": round(best, 2), "end_r": round(-1.0 if stopped else move_r, 2),
            "pnl_usd": round(pnl, 2), "pnl_r": round(pnl / wl, 2) if wl else None,
            "exit": last, "bars": len(bars)}


def _bars_for(d: dict, df, now: dt.datetime):
    """The idea's 1h bars: from the first bar that opens at or after the send time (no
    pre send highs or lows), exactly max hold bars. None until they have all closed."""
    t = dt.datetime.fromisoformat(d["t"])
    start = t if (t.minute == 0 and t.second == 0) else \
        t.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
    need = int(d.get("max_hold_h") or MAX_HOLD_H)
    if df is None or len(df) == 0:
        return None
    sel = df[df.index >= start].iloc[:need]
    if len(sel) < need or sel.index[-1] + dt.timedelta(hours=1) > now:
        return None
    return sel


def grade_due(*, now: dt.datetime | None = None, fetch=None) -> int:
    """Grade every sent idea whose max hold has closed. One candle fetch per coin.
    fetch(coin, limit) -> 1h DataFrame (tests). Returns the number graded."""
    now = now or _now()
    idx = load_index()
    if idx is None:
        return 0                                  # unreadable: never rewrite it
    db = _db()
    keep = []
    for e in idx:                                 # prune blobs and entries past KEEP_DAYS
        try:
            old = now - dt.datetime.fromisoformat(e["t"]) > dt.timedelta(days=KEEP_DAYS)
        except (KeyError, ValueError, TypeError):
            old = True
        if old:
            try:
                db.delete_state(f"grid_idea:{e.get('id')}")
            except Exception as exc:              # noqa: BLE001
                log.warning("grid ideas: prune %s failed (%s)", e.get("id"), exc)
        else:
            keep.append(e)
    pruned = len(keep) != len(idx)
    idx = keep
    due = []
    for e in idx:
        if "grade" in e:
            continue
        try:
            t = dt.datetime.fromisoformat(e["t"])
        except (KeyError, ValueError, TypeError):
            continue
        if now - t > dt.timedelta(days=8):
            e["grade"] = {"no_data": True}
        elif now >= t + dt.timedelta(hours=MAX_HOLD_H + 1, minutes=5):
            due.append((e, t))
    if not due:
        if pruned or any(e.get("grade", {}).get("no_data") for e in idx):
            _save_index(idx)
        return 0
    if fetch is None:
        from utils.exchange import get_ohlcv

        def fetch(coin, limit):                   # noqa: E306
            return get_ohlcv(f"{coin}-USD", "1h", limit, exchange="mexc")
    cache: dict = {}
    n = 0
    for e, t in due:
        try:
            n += _grade_one(e, t, due, cache, fetch, db, now)
        except Exception as exc:                  # noqa: BLE001
            log.warning("grid ideas: grading %s skipped (%s)", e.get("id"), exc)
    _save_index(idx)
    return n


def _grade_one(e, t, due, cache, fetch, db, now) -> int:
    coin = e["coin"]
    if coin not in cache:
        oldest = min(tt for ee, tt in due if ee["coin"] == coin)
        limit = int(min(200, (now - oldest).total_seconds() // 3600 + 4))
        try:
            cache[coin] = fetch(coin, limit)
        except Exception as exc:              # noqa: BLE001
            log.warning("grid ideas: no candles for %s (%s)", coin, exc)
            cache[coin] = None
    raw = db.get_state(f"grid_idea:{e['id']}")
    try:
        d = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        d = None
    if not d:
        e["grade"] = {"no_data": True}
        return 0
    bars = _bars_for(d, cache[coin], now)
    if bars is None:
        return 0                              # try again next slot (8 day cut off above)
    g = simulate(d, bars)
    d["grade"] = g
    db.set_state(f"grid_idea:{e['id']}", json.dumps(d, default=float))
    e["grade"] = {k: g[k] for k in ("stop_hit", "best_r", "pnl_r", "end_r")}
    return 1


def weekly_line(now: dt.datetime | None = None) -> str:
    """'Grid ideas last 7 days: N sent, X% would have hit the stop, average R'. R only."""
    now = now or _now()
    try:
        grade_due(now=now)
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: grading failed (%s)", exc)
    def _in_week(e) -> bool:
        try:
            return now - dt.datetime.fromisoformat(e["t"]) <= dt.timedelta(days=7)
        except (KeyError, ValueError, TypeError):
            return False
    idx = [e for e in (load_index() or []) if _in_week(e)]
    if not idx:
        return ""
    g = [e["grade"] for e in idx if e.get("grade") and not e["grade"].get("no_data")]
    head = f"<b>Grid ideas last 7 days:</b> {len(idx)} sent"
    if not g:
        return head + ", none graded yet."
    stop = sum(1 for x in g if x.get("stop_hit")) / len(g) * 100
    pr = [x["pnl_r"] for x in g if x.get("pnl_r") is not None]
    avg = f"{sum(pr) / len(pr):+.2f}R" if pr else "n/a"
    best = sum(x.get("best_r") or 0 for x in g) / len(g)
    return (f"{head} ({len(g)} graded), {stop:.0f}% would have hit the stop, average {avg} "
            f"(grid estimate), average best move {best:+.1f}R.")
