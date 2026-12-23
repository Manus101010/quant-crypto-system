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
its state changed. Geometry is sized against his rules with guard.check_grid (stop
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
MAX_HOLD_H = 3
DEDUPE_H = 24
LEVERAGES = (5, 4, 3)                  # his rule: at least 3x; capped at 5x here
SCALES = (1.0, 0.8, 0.65, 0.5, 0.35)   # stop side distance, tightened until the guard passes
INDEX_KEY = "grid_ideas:index"
INDEX_MAX = 300
MAKER_FEE = 0.0002
TAKER_FEE = 0.00055
BOARD_TTL_S = 900                      # reuse a board this fresh (failed send retries, MEXC limits)
_board_cache: dict = {}
FOOTER = "<i>Your setups, not backtest proven. Every idea is tracked so we learn which ones pay.</i>"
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
def load_index() -> list[dict]:
    try:
        raw = _db().get_state(INDEX_KEY)
        return json.loads(raw) if raw else []
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: index unreadable (%s)", exc)
        return []


def _save_index(idx: list[dict]) -> None:
    _db().set_state(INDEX_KEY, json.dumps(idx[-INDEX_MAX:]))


def _recent(idx: list[dict], now: dt.datetime) -> dict:
    """{coin: last state sent} within DEDUPE_H."""
    out = {}
    for e in idx:
        try:
            if now - dt.datetime.fromisoformat(e["t"]) < dt.timedelta(hours=DEDUPE_H):
                out[e["coin"]] = e["state"]
        except (KeyError, ValueError, TypeError):
            continue
    return out


# ── sizing ────────────────────────────────────────────────────────────────────
def size(row: dict, mode: str, investment: float, mmr: float) -> dict | None:
    """Least wide stop side that passes guard.check_grid at the highest leverage in 5..3x.
    None if no range fits his rules (too volatile right now)."""
    from guard import preflight as pf
    px = float(row.get("last") or row["price"])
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
        if short:
            hi, lo = px + d, lo_far
            stop = hi * 1.003                   # Bybit only takes a stop beyond the range top
        else:
            lo, hi = px - d, hi_far
            stop = lo * 0.997
        if not (0 < lo < px < hi):
            continue
        grids = int(min(50, max(6, round((hi - lo) / max(px * 0.005, 0.4 * a)))))
        for lev in LEVERAGES:
            v = pf.check_grid(mode, lo, hi, grids, lev, investment, stop, px, mmr=mmr)
            if v.ok:
                m = v.metrics
                return {"mode": mode, "lo": lo, "hi": hi, "grids": grids, "leverage": lev,
                        "investment": investment, "stop": stop, "entry": px,
                        "tp": lo if short else hi, "max_hold_h": MAX_HOLD_H,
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
        return f"{pct}, still running: {r.get('why') or 'SAR under price'}; long gate open"
    return r.get("why") or ""


# ── selection ─────────────────────────────────────────────────────────────────
def select(b: dict, *, longs_ok: bool, recent: dict | None = None,
           investment: float | None = None, mmr: float | None = None) -> dict:
    """{ideas, watch, skips} from a movers board. Pure apart from the guard maths."""
    recent = recent or {}
    investment = investment if investment is not None else _investment()
    mmr = mmr if mmr is not None else _mmr()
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
    cands.sort(key=lambda x: -(x[0].get("score") or 0))
    ideas = []
    for r, mode in cands:
        if len(ideas) >= MAX_IDEAS:
            break
        if recent.get(r["base"]) == r["state"]:
            continue                            # same coin, same state, already sent in 24h
        try:
            plan = size(r, mode, investment, mmr)
        except Exception as exc:                # noqa: BLE001
            log.warning("grid ideas: sizing %s failed (%s)", r.get("base"), exc)
            plan = None
        if not plan:
            skips.append((r["base"], "no range fits your 25% rule at 3x"))
            continue
        ideas.append({"coin": r["base"], "state": r["state"], "score": r.get("score") or 0,
                      "pct": r.get("pct"), "why": _why(r), **plan})
    watch.sort(key=lambda r: -(r.get("pct") or 0))
    return {"ideas": ideas, "watch": watch[:MAX_WATCH], "skips": skips}


# ── text ──────────────────────────────────────────────────────────────────────
def idea_text(i: int, d: dict) -> str:
    side = "Short" if d["mode"] == "short" else "Long"
    icon = "🔻" if d["mode"] == "short" else "🚀"
    lines = [
        f"{i}. {icon} <b>{d['coin']}: {side} grid</b> (score {d['score']})",
        f"Range <b>{_p(d['lo'])}</b> to <b>{_p(d['hi'])}</b> · <b>{d['grids']} grids</b>",
        f"Leverage <b>{d['leverage']}x</b> · Investment <b>${d['investment']:,.0f}</b>",
        f"Stop loss <b>{_p(d['stop'])}</b> (required: set it in TP/SL)",
        f"Take profit: close it within {d['max_hold_h']}h, or TP at {_p(d['tp'])}",
        f"Why: {d['why']}.",
    ]
    if d.get("worst_loss") is not None:
        liq = f", liquidation about {_p(d['liq'])}, beyond the stop" if d.get("liq") and math.isfinite(d["liq"]) else ""
        lines.append(f"Worst case at the stop about ${d['worst_loss']:.2f}{liq}")
    return "\n".join(lines)


def render(sel: dict, note: str = "") -> str:
    if sel["ideas"]:
        out = [f"🧮 <b>Grid ideas</b> ({len(sel['ideas'])}, your setups)", HOW, "",
               "\n\n".join(idea_text(i + 1, d) for i, d in enumerate(sel["ideas"])), ""]
    else:
        out = ["🧮 <b>Grid ideas</b>: nothing clean right now."]
    for r in sel["watch"]:
        out.append(f"⏳ Watch <b>{r['base']}</b> {r['pct']:+.0f}%: stretched up, wait for the roll over.")
    if sel["skips"]:
        out.append("Skip: " + ", ".join(f"{c} ({why})" for c, why in sel["skips"][:5]))
    if note:
        out.append(note)
    out.append(FOOTER)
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
            from desk import movers
            uni = bybit_universe()
            if uni is None:
                note = "⚠️ Bybit coin list missing: check each coin is on Bybit before entering."
            hit = _board_cache.get("b")
            if hit and (now - hit[0]).total_seconds() < BOARD_TTL_S:
                board = hit[1]
            else:
                board = movers.board(universe=uni)
                _board_cache["b"] = (now, board)
        sel = select(board, longs_ok=_longs_ok(), recent=_recent(load_index(), now))
        for d in sel["ideas"]:
            d["t"] = now.isoformat(timespec="minutes")
            d["id"] = f"{now:%Y%m%dT%H%M}:{d['coin']}"
        return render(sel, note), sel["ideas"]
    except Exception as exc:                      # noqa: BLE001
        log.error("grid ideas: section failed, sending without it (%s)", exc)
        return "", []


def record(ideas: list[dict], status: str = "ok") -> None:
    """Save sent ideas for dedupe and grading. Only when the message went out (or may
    have): a definite failure is retried next poll and rebuilt fresh. Never raises."""
    if not ideas or status not in ("ok", "unknown"):
        return
    try:
        db = _db()
        idx = load_index()
        for d in ideas:
            db.set_state(f"grid_idea:{d['id']}", json.dumps(d, default=float))
            idx.append({"id": d["id"], "t": d["t"], "coin": d["coin"], "state": d["state"]})
        _save_index(idx)
    except Exception as exc:                      # noqa: BLE001
        log.error("grid ideas: could not record sent ideas (%s)", exc)


# ── grading ───────────────────────────────────────────────────────────────────
def simulate(d: dict, bars) -> dict:
    """Grade one idea on its 1h bars (DataFrame open/high/low/close, from the bar that
    holds the send time through the max hold). Adverse extreme is walked first in each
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
    for j, (o, h, l, c) in enumerate(zip(bars["open"], bars["high"], bars["low"], bars["close"])):
        o = entry if j == 0 else float(o)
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
    """The idea's 1h bars, or None if its max hold has not fully closed in the data."""
    t = dt.datetime.fromisoformat(d["t"])
    start = t.replace(minute=0, second=0, microsecond=0)
    need = int(d.get("max_hold_h") or MAX_HOLD_H) + (1 if t.minute else 0)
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
        return 0
    if fetch is None:
        from utils.exchange import get_ohlcv

        def fetch(coin, limit):                   # noqa: E306
            return get_ohlcv(f"{coin}-USD", "1h", limit, exchange="mexc")
    cache: dict = {}
    db, n = _db(), 0
    for e, t in due:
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
        if not raw:
            e["grade"] = {"no_data": True}
            continue
        d = json.loads(raw)
        bars = _bars_for(d, cache[coin], now)
        if bars is None:
            continue                              # try again next slot (8 day cut off above)
        g = simulate(d, bars)
        d["grade"] = g
        db.set_state(f"grid_idea:{e['id']}", json.dumps(d, default=float))
        e["grade"] = {k: g[k] for k in ("stop_hit", "best_r", "pnl_r", "end_r")}
        n += 1
    _save_index(idx)
    return n


def weekly_line(now: dt.datetime | None = None) -> str:
    """'Grid ideas last 7 days: N sent, X% would have hit the stop, average R'. R only."""
    now = now or _now()
    try:
        grade_due(now=now)
    except Exception as exc:                      # noqa: BLE001
        log.warning("grid ideas: grading failed (%s)", exc)
    idx = [e for e in load_index()
           if now - dt.datetime.fromisoformat(e["t"]) <= dt.timedelta(days=7)]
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
