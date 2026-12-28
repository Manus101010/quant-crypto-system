"""
Bybit account view for the scanner's own Telegram chat. Read only, signal only.

The Supabase edge function bybit-eye reads the account every minute with a Read-Only
key and queues alerts in bybit_alerts. This module (called by the monitor loop) sends
them, passes /addbot and /rmbot on to it, and gives one line for the scan message.
Does nothing without Supabase. Never shows balances or realised totals.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from html import escape

from utils.logger import get_logger

log = get_logger(__name__)
STALE_MIN = 10
MAX_ALERT_AGE_H = 6      # after a relay outage, old alerts are dropped, not replayed


def _client():
    from config import SUPABASE_KEY, SUPABASE_URL
    if not (SUPABASE_URL and SUPABASE_KEY):
        return None
    from triggers import supastore
    return supastore._c()


def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def sync_bots(c=None, bots: dict | None = None) -> None:
    """Copy the /addbot list to the watcher. A bot it already stopped is not restarted."""
    c = c or _client()
    if c is None:
        return
    if bots is None:
        from guard.ledger import Ledger
        bots = Ledger().grid_bots()
    have = {r["bot_id"]: r["active"] for r in
            (c.table("bybit_watch").select("bot_id,active").execute().data or [])}
    new = [{"bot_id": b, "symbol": (v or {}).get("symbol") or ""}
           for b, v in bots.items() if b not in have]
    if new:
        c.table("bybit_watch").insert(new).execute()
    for b, active in have.items():
        if active and b not in bots:
            c.table("bybit_watch").update({"active": False}).eq("bot_id", b).execute()


def send_alerts(send, c=None, now: dt.datetime | None = None) -> int:
    """Send queued alerts as one message; marked delivered only if Telegram took it."""
    c = c or _client()
    if c is None:
        return 0
    now = now or dt.datetime.now(dt.timezone.utc)
    rows = (c.table("bybit_alerts").select("id,key,text,created_at,kind,facts,ai_text,ai_verdict")
            .is_("delivered_at", "null").order("id").limit(50).execute().data or [])
    if not rows:
        return 0
    fresh = [r for r in rows if now - _ts(r["created_at"]) < dt.timedelta(hours=MAX_ALERT_AGE_H)]
    asks = [r for r in fresh if r.get("kind") == "ask_coin"]
    plain = [r for r in fresh if r not in asks and not str(r.get("kind") or "").startswith("ow_")]
    stamp = {"delivered_at": now.isoformat()}
    sent = 0
    if plain and send(("🚨" if any(r["text"].startswith("GET OUT") for r in plain) else "🔔") + " <b>Bybit</b>\n" + "\n".join("• " + escape(r["text"], quote=False) for r in plain)):
        sent += len(plain)
        c.table("bybit_alerts").update(stamp).in_("id", [r["id"] for r in plain]).execute()
    if asks:                                           # one question is enough, the newest
        if send("🔭 <b>Overwatch</b>\n" + escape(asks[-1]["text"]), buttons=[]):
            sent += 1
            c.table("bybit_alerts").update(stamp).in_("id", [r["id"] for r in asks]).execute()
    # Only the newest read of each trade matters if several have piled up.
    reads = {r["key"]: r for r in fresh if r not in plain and r not in asks}
    for r in reads.values():
        extra = _overwatch(r, now)
        if send(extra.pop("message")):
            sent += 1
            extra.update(stamp)
        if extra:                                      # keep the wording, so a retry isn't paid twice
            c.table("bybit_alerts").update(extra).eq("id", r["id"]).execute()
    skip = [r["id"] for r in rows if r not in plain and r not in asks and r not in reads.values()]
    if skip:
        c.table("bybit_alerts").update(stamp).in_("id", skip).execute()
    return sent


ICON = {"HEALTHY": "🟢", "WATCH": "🟠", "ROLLING OVER": "🔴", "GET OUT": "🚨"}


def _overwatch(r: dict, now: dt.datetime) -> dict:
    """Word one Overwatch read. Claude if it can, the rule written text if not."""
    f = r.get("facts") or {}
    ai = {"text": r["ai_text"], "verdict": r.get("ai_verdict")} if r.get("ai_text") else None
    if not ai and now - _ts(r["created_at"]) < dt.timedelta(minutes=20):    # don't pay to word old news
        from utils import overwatch_ai
        ai = overwatch_ai.write(r["kind"], f, r["text"])
    note = "" if ai else _ai_note(now)
    state = f.get("state") or "WATCH"
    if ai and list(ICON).index(ai["verdict"]) > list(ICON).index(state):
        state = ai["verdict"]                          # one verdict: the more careful of the two
    head = f"{ICON.get(state, '🟠')} <b>Overwatch · {escape(str(f.get('symbol') or '').replace('USDT', ''))} {escape(str(f.get('side') or ''))} · {escape(state.capitalize())}</b>"
    body = ai["text"] if ai else r["text"].split("\n", 1)[-1]
    body += note
    if f.get("price") and r.get("created_at"):          # at 15x a minute old number can look wrong
        from zoneinfo import ZoneInfo
        from config import home_tz
        head += f"\n<i>Read at {_ts(r['created_at']).astimezone(ZoneInfo(home_tz(now))):%H:%M:%S}, price {f['price']:g}</i>"
    out = {"message": f"{head}\n{escape(body, quote=False)}"}
    return {**out, "ai_text": ai["text"], "ai_verdict": ai["verdict"], "ai_cost": ai["cost"]} if ai and "cost" in ai else out


def overwatch_text(c=None) -> str:
    """Latest read of every trade he is watching, for /overwatch. Free: no AI call."""
    c = c or _client()
    if c is None:
        return "Overwatch needs the Supabase connection."
    now = dt.datetime.now(dt.timezone.utc)
    rows = c.table("overwatch_state").select("last_text,updated_at").execute().data or []
    live = [r["last_text"] for r in rows if now - _ts(r["updated_at"]) < dt.timedelta(minutes=15)]
    return "🔭 <b>Overwatch</b>\n" + "\n\n".join(escape(t, quote=False) for t in live) if live else (
        "🔭 No open trade that Overwatch can see. I spot a new grid bot within a minute or two and ask which coin it is.")


def _ai_note(now: dt.datetime) -> str:
    """Say once a day that Claude's wording is off, so an empty credit balance isn't silent."""
    from triggers import db
    from utils import overwatch_ai
    if not overwatch_ai.last_error:
        return ""
    key = "overwatch:ai_note"
    if db.get_state(key) == now.date().isoformat():
        return ""
    db.set_state(key, now.date().isoformat())
    return "\n(Plain wording: Claude isn't available. Your API credit may have run out.)"


def live_coins(c=None, now: dt.datetime | None = None) -> set[str]:
    """Coins Overwatch is watching right now (read in the last 15 minutes)."""
    c = c or _client()
    if c is None:
        return set()
    now = now or dt.datetime.now(dt.timezone.utc)
    rows = c.table("overwatch_state").select("symbol,updated_at").order("updated_at", desc=True).limit(20).execute().data or []
    return {r["symbol"].replace("USDT", "") for r in rows if now - _ts(r["updated_at"]) < dt.timedelta(minutes=15)}


def _recent_ideas(hours: int = 12) -> list[dict]:
    """The grid ideas sent in the last hours, newest first. [] on any trouble."""
    try:
        import json
        from desk import grid_ideas
        from triggers import db
        now, out = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None), []
        for e in reversed(grid_ideas.load_index() or []):
            if now - dt.datetime.fromisoformat(e["t"]) > dt.timedelta(hours=hours):
                break
            if raw := db.get_state(f"grid_idea:{e['id']}"):
                out.append(json.loads(raw))
        return out
    except Exception as exc:                            # noqa: BLE001
        log.warning("recent ideas unavailable: %s", exc)
        return []


def _take_idea(coin: str, side: str, opened: float | None = None) -> str:
    """If the new bot matches an idea the app sent, mark it taken and quote its plan."""
    d = next((d for d in _recent_ideas() if d["coin"] == coin and d["mode"] == side), None)
    if not d:
        return "This is your own trade, not one of my ideas. I'll watch it just the same."
    sent = dt.datetime.fromisoformat(d["t"]).replace(tzinfo=dt.timezone.utc)
    late = (opened - sent.timestamp()) / 3600 if opened else 0
    if late > 1:                                        # his AT long: 4h 22m after the idea, 16% higher
        return (f"I sent {coin} {side} {late:.0f}h before you opened this, at {d['entry']:g}. That plan is out of date, "
                "so I'm treating this as your own trade.")
    try:
        import json
        from triggers import db
        db.set_state(f"grid_idea:{d['id']}", json.dumps({**d, "taken": True}, default=float))
    except Exception as exc:                            # noqa: BLE001
        log.warning("could not mark the idea taken: %s", exc)
    return f"This is {d.get('agent') or 'Quantcore'}'s idea. Its plan: wrong past {d['stop']:g}, take profit {d['tp']:g}, close within {d['max_hold_h']}h."


STOP_STEPS = ("<b>Set a stop now:</b> in Bybit go to <b>All Trading Bots</b>, tap <b>TP/SL</b> under the bot, "
              "switch Stop Loss from USDT to <b>%</b>, enter <b>20</b>. No price needed. Bybit runs it while you sleep. I can't.")


NAMED = re.compile(r"\s*\$?([A-Za-z0-9]{1,20}?)(?:/?USDT?)?[\s,]+(long|short)\s*[.!]?\s*$", re.I)


def answer(text: str, c=None) -> str | None:
    """'CATI long' names the new bot. A pasted Bot ID works too. Anything else: None."""
    t = text.strip()
    if re.fullmatch(r"/?ideas?\s*[?!.]?", t, re.I):
        from agents import team
        return team.on_demand()
    if re.fullmatch(r"/?(the )?(team|agents)\s*[?!.]?", t, re.I):
        from agents import roster
        return roster.text()
    if re.fullmatch(r"\d{15,22}", t):
        from triggers import db
        from utils.tg_commands import handle
        handle(f"/addbot {t}")
        db.set_state(AWAIT, t)
        return "🔭 Got the Bot ID. Reading its full setup from Bybit now, about a minute."
    m = NAMED.match(t)
    if not m or m.group(1).upper() in {"HOW", "GO", "GOING", "SO", "TOO", "AS", "VERY", "STILL", "NO", "NOT", "HERE", "IT", "THIS", "WAS", "IS"}:
        return None
    c = c or _client()
    if c is None:
        return "I can't reach the database right now. Try again in a minute."
    rows = c.table("bybit_state").select("snapshot").eq("id", 1).execute().data
    new = ((rows or [{}])[0].get("snapshot") or {}).get("fresh")
    if not new:
        return "I can't see a new grid bot that needs naming. I'll ask as soon as I spot one."
    if new.get("unsure"):
        return ("I can't watch this one by coin name: I can't tell what you put into it. "
                "Paste the Bot ID of each open bot (Bybit, bot Details page).")
    coin, side = m.group(1).upper(), m.group(2).lower()
    c.table("overwatch_manual").upsert({"open_id": new["id"], "symbol": f"{coin}USDT", "side": side}).execute()
    try:
        c.rpc("run_overwatch", {}).execute()            # read it now, not at the next 5 minute mark
        when = "in under a minute"
    except Exception as exc:                            # noqa: BLE001
        log.warning("could not start the first read: %s", exc)
        when = "within about 5 minutes"
    return (f"🔭 Got it: {coin} {side}. My first read comes {when}.\n"
            f"{_take_idea(coin, side, new.get('opened'))}\n"
            f"{STOP_STEPS}\n"
            "Wrong coin? Just send the right one.\n"
            "I can't see its range, grids, leverage or stop this way. Paste its Bot ID (Bybit, bot Details page) and I can.")


AWAIT = "overwatch:await_bot"


def bot_setup(b: dict) -> str:
    """Everything Bybit says about one bot, so he can see I have the whole picture."""
    d, n = b.get("detail") or {}, lambda k: float((b.get("detail") or {}).get(k) or 0)
    coin, side = escape(str(b.get("symbol") or "").replace("USDT", "")), escape(str(b.get("side") or ""))
    mark, liq, stop, tp = float(b.get("mark") or 0), float(b.get("liq") or 0), n("stop_loss_price"), n("take_profit_price")
    out = [f"🔭 <b>I can see the whole trade: {coin} {side}</b>",
           f"Range {n('min_price'):g} to {n('max_price'):g} · {int(n('cell_number'))} grids · {n('leverage'):g}x · {n('total_investment'):.2f} USDT",
           f"Price {mark:g} · P&L {100 * n('pnl_per'):+.2f}%"]
    trail, pct = n("trailing_stop_per"), n("stop_loss_per")
    has = [f"stop {stop:g}"] if stop else [f"stop at {100 * pct:g}% loss"] if pct else []
    exit_eq, eq = n("trailing_stop_exit_equity"), n("equity")
    at = f" (closes at about {100 * ((1 + n('pnl_per')) * exit_eq / eq - 1):+.1f}%)" if trail and exit_eq and eq else ""
    has += [f"trailing stop {100 * trail:g}%{at}"] if trail else []
    has += [f"take profit {tp:g}"] if tp else []
    out.append(("Set in Bybit: " + ", ".join(has)) if has else "")
    if not (stop or pct or trail):
        out.append("⚠️ <b>No stop loss is set on this bot.</b>\n" + STOP_STEPS)
    if liq and mark:
        out.append(f"Liquidation {liq:g}, {abs(liq / mark - 1) * 100:.1f}% away")
    out.append("My first read of the chart is next.")
    return "\n".join(x for x in out if x)


def _await_bot(c, send) -> None:
    """After he pastes a Bot ID: show its setup and start the first read as soon as it is in."""
    from triggers import db
    want = db.get_state(AWAIT)
    if not want:
        return
    rows = c.table("bybit_state").select("snapshot").eq("id", 1).execute().data
    b = next((b for b in ((rows or [{}])[0].get("snapshot") or {}).get("bots") or [] if str(b.get("bot_id")) == want), None)
    if b is None:
        return
    db.set_state(AWAIT, "")
    if b.get("error"):
        send(f"⚠️ Bybit won't show me that bot: {escape(str(b['error']))}. Check the Bot ID and paste it again.")
    elif b.get("closed"):
        send("That bot has already closed, so there is nothing to watch.")
    else:
        send(bot_setup(b))
        c.rpc("run_overwatch", {}).execute()


def health(c=None, now: dt.datetime | None = None) -> str | None:
    """Tell him once if a watcher stops, and once when it is back. Silence must mean all is well."""
    from triggers import db
    c = c or _client()
    if c is None:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    rows = c.table("bybit_state").select("snapshot,updated_at").eq("id", 1).execute().data
    if not rows:
        return None
    snap, bad = rows[0].get("snapshot") or {}, ""
    if now - _ts(rows[0]["updated_at"]) > dt.timedelta(minutes=10):
        bad = "I have stopped seeing your Bybit account, so no warnings right now. Keep an eye on your trade yourself."
    elif snap.get("positions") or snap.get("manual") or any(not b.get("closed") and not b.get("error") for b in snap.get("bots") or []):
        cfg = c.table("overwatch_config").select("live,last_ok,last_error").eq("id", 1).execute().data or [{}]
        ok = cfg[0].get("last_ok")
        if cfg[0].get("live") and (not ok or now - _ts(ok) > dt.timedelta(minutes=20)):
            bad = "Overwatch can't read your trade" + (f" ({cfg[0]['last_error']})" if cfg[0].get("last_error") else "") + ". The basic Bybit warnings still work."
    was = db.get_state("overwatch:health") or ""
    if bool(bad) == bool(was):
        return None
    db.set_state("overwatch:health", bad)
    return f"⚠️ {escape(bad, quote=False)}" if bad else "✅ Overwatch is back and watching."


def _backup_details(c) -> None:
    """Keep the backup sender's Telegram details current, only if he switched it on."""
    from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    cfg = c.table("overwatch_config").select("backup").eq("id", 1).execute().data
    if cfg and cfg[0].get("backup") and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        c.rpc("telegram_backup_set", {"token": TELEGRAM_BOT_TOKEN, "chat": str(TELEGRAM_CHAT_ID)}).execute()


BEDTIME_HOUR = 22                                  # on his clock (config.TRAVEL)
BEDTIME_KEY = "bybit:bedtime"


def bedtime(c=None, now: dt.datetime | None = None) -> tuple[str, str] | None:
    """(night, message) once it is 10pm where he is. The message is "" when there is nothing to say.

    None means not yet, already done tonight, or the account reading is old (tried again next minute;
    health() is the one that says the watcher has stopped)."""
    from zoneinfo import ZoneInfo
    from config import home_tz
    from triggers import db
    now = now or dt.datetime.now(dt.timezone.utc)
    local = now.astimezone(ZoneInfo(home_tz(now)))
    night = local.date().isoformat()
    if local.hour < BEDTIME_HOUR or db.get_state(BEDTIME_KEY) == night:
        return None
    c = c or _client()
    if c is None:
        return None
    rows = c.table("bybit_state").select("snapshot,error,updated_at").eq("id", 1).execute().data
    if not rows or rows[0].get("error") or now - _ts(rows[0]["updated_at"]) > dt.timedelta(minutes=STALE_MIN):
        return None
    snap = rows[0].get("snapshot") or {}
    bare, hidden = [], []
    for b in snap.get("bots") or []:
        if b.get("closed"):
            continue
        coin = escape(str(b.get("symbol") or "").replace("USDT", ""))
        name = f"{coin} {b.get('side') or ''}".strip() or f"bot {b.get('bot_id')}"
        d = b.get("detail") or {}
        if b.get("error"):
            hidden.append(f"I can't see whether your {name} bot has a stop: Bybit won't show it to me.")
        elif not any(float(d.get(k) or 0) for k in ("stop_loss_price", "stop_loss_per", "trailing_stop_per")):
            bare.append(f"Your {name} bot has no Stop Loss and no Trailing Stop.")
    fresh, m = snap.get("fresh"), snap.get("manual") or {}
    if fresh:
        coin = escape(str(m.get("symbol") or "").replace("USDT", ""))
        name = f"your {coin} {escape(str(m.get('side') or ''))} bot" if coin else "your new bot"
        if fresh.get("unsure"):
            name = "your bots without a Bot ID"
        hidden.append(f"I can't see whether {name} has a stop: I have no Bot ID. Check it in Bybit, "
                      "or paste the Bot ID (bot Details page).")
    elif snap.get("scan", "ok") != "ok" and snap.get("blind"):
        hidden.append("I can't see whether your bots without a Bot ID have a stop.")
    if not (bare or hidden):
        return night, ""
    fix = ["To set one: All Trading Bots, tap TP/SL under the bot, switch Stop Loss from USDT to <b>%</b>, enter <b>20</b>."] if bare else []
    return night, "\n".join(["🌙 <b>Before bed</b>", *bare, *hidden, *fix])


def _bedtime(c, send) -> None:
    from triggers import db
    due = bedtime(c)
    if due and (not due[1] or send(due[1])):           # not sent means try again
        db.set_state(BEDTIME_KEY, due[0])


_last_health = 0.0


def relay() -> int:
    """Send whatever is queued now. Called every ~20 s between polls, so it stays cheap."""
    c = _client()
    if c is None:
        return 0
    from utils import telegram
    global _last_health
    if time.monotonic() - _last_health > 60:
        _last_health = time.monotonic()
        try:
            if msg := health(c):
                telegram.send_message(msg)
        except Exception as exc:                        # noqa: BLE001 (alerts still go out)
            log.warning("overwatch health check failed: %s", exc)
    try:
        _await_bot(c, telegram.send_message)
    except Exception as exc:                            # noqa: BLE001 (alerts still go out)
        log.warning("bot setup message failed: %s", exc)
    try:
        _bedtime(c, telegram.send_message)
    except Exception as exc:                            # noqa: BLE001 (alerts still go out)
        log.warning("bedtime check failed: %s", exc)
    return send_alerts(telegram.send_message, c)


def run() -> None:
    c = _client()
    if c is None:
        return
    from utils import telegram
    try:
        sync_bots(c)
        _backup_details(c)
    except Exception as exc:                        # noqa: BLE001 (alerts still go out)
        log.warning("bybit_eye: bot sync failed: %s", type(exc).__name__)
    send_alerts(telegram.send_message, c)


def _view(c=None, now: dt.datetime | None = None):
    """(items, problem). Items are short lines for open bots and positions."""
    c = c or _client()
    if c is None:
        return [], None
    rows = c.table("bybit_state").select("snapshot,error,updated_at").eq("id", 1).execute().data
    if not rows or not rows[0].get("snapshot"):
        return [], "not reading your account yet"
    s = rows[0]
    now = now or dt.datetime.now(dt.timezone.utc)
    if s.get("error") or now - _ts(s["updated_at"]) > dt.timedelta(minutes=STALE_MIN):
        return [], "can't read your account right now"
    items = []
    for b in s["snapshot"].get("bots") or []:
        if b.get("closed"):
            continue
        sym = escape(str(b.get("symbol") or b.get("bot_id")).replace("USDT", ""))
        if b.get("error"):
            items.append(f"{sym} bot: couldn't read it")
            continue
        cost = float(b.get("funding_cost_pct_hr") or 0)
        fund = f"funding costs you {cost:.4f}%/h" if cost > 0 else f"funding pays you {-cost:.4f}%/h"
        items.append(f"{sym} {b.get('side')} grid at {float(b.get('mark') or 0):g} · {fund}")
    for p in s["snapshot"].get("positions") or []:
        side = "short" if str(p.get("side")).lower() == "sell" else "long"
        items.append(f"{escape(str(p.get('symbol')).replace('USDT', ''))} {side} at "
                     f"{float(p.get('markPrice') or 0):g}")
    return items, None


def summary_line(c=None, now=None) -> str:
    """One block for the scan message; empty when there is nothing open."""
    items, problem = _view(c, now)
    if problem:
        return f"👛 <b>Bybit:</b> {problem}."
    return "👛 <b>Your open Bybit trades</b>\n" + "\n".join("• " + i for i in items) if items else ""


def status_text(c=None, now=None) -> str:
    return summary_line(c, now) or ("👛 Nothing open that I can see on Bybit. "
                                    "I spot a new grid bot within a minute or two and ask which coin it is.")
