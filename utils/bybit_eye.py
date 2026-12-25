"""
Bybit account view for the scanner's own Telegram chat. Read only, signal only.

The Supabase edge function bybit-eye reads the account every minute with a Read-Only
key and queues alerts in bybit_alerts. This module (called by the monitor loop) sends
them, passes /addbot and /rmbot on to it, and gives one line for the scan message.
Does nothing without Supabase. Never shows balances or realised totals.
"""
from __future__ import annotations

import datetime as dt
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
    plain = [r for r in fresh if not str(r.get("kind") or "").startswith("ow_")]
    stamp = {"delivered_at": now.isoformat()}
    sent = 0
    if plain and send("🔔 <b>Bybit</b>\n" + "\n".join("• " + escape(r["text"]) for r in plain)):
        sent += len(plain)
        c.table("bybit_alerts").update(stamp).in_("id", [r["id"] for r in plain]).execute()
    # Only the newest read of each trade matters if several have piled up.
    reads = {r["key"]: r for r in fresh if r not in plain}
    for r in reads.values():
        extra = _overwatch(r, now)
        if send(extra.pop("message")):
            sent += 1
            extra.update(stamp)
        if extra:                                      # keep the wording, so a retry isn't paid twice
            c.table("bybit_alerts").update(extra).eq("id", r["id"]).execute()
    skip = [r["id"] for r in rows if r not in plain and r not in reads.values()]
    if skip:
        c.table("bybit_alerts").update(stamp).in_("id", skip).execute()
    return sent


ICON = {"HEALTHY": "🟢", "WATCH": "🟠", "ROLLING OVER": "🔴"}


def _overwatch(r: dict, now: dt.datetime) -> dict:
    """Word one Overwatch read. Claude if it can, the rule written text if not."""
    f = r.get("facts") or {}
    ai = {"text": r["ai_text"], "verdict": r.get("ai_verdict")} if r.get("ai_text") else None
    if not ai and now - _ts(r["created_at"]) < dt.timedelta(minutes=20):    # don't pay to word old news
        from utils import overwatch_ai
        ai = overwatch_ai.write(r["kind"], f, r["text"])
    state = f.get("state") or "WATCH"
    head = f"{ICON.get(state, '🟠')} <b>Overwatch · {escape(str(f.get('symbol') or '').replace('USDT', ''))} {escape(str(f.get('side') or ''))} · {escape(state.capitalize())}</b>"
    body = ai["text"] if ai else r["text"].split("\n", 1)[-1]
    if ai and ai["verdict"] != state:
        body += f"\nMy scoring says {state.lower()}, but on balance I read it as {ai['verdict'].lower()}."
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
        "🔭 No open trade that Overwatch can see. For a grid bot, send /addbot BOTID first.")


def relay() -> int:
    """Send whatever is queued now. Called every ~20 s between polls, so it stays cheap."""
    c = _client()
    if c is None:
        return 0
    from utils import telegram
    return send_alerts(telegram.send_message, c)


def run() -> None:
    c = _client()
    if c is None:
        return
    from utils import telegram
    try:
        sync_bots(c)
    except Exception as exc:                        # noqa: BLE001 (alerts still go out)
        log.warning("bybit_eye: bot sync failed: %s", exc)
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
                                    "For a grid bot, send /addbot BOTID first.")
