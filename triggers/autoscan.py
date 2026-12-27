"""
Scheduled Scan & Arm — the cloud monitor calls `run_due()` every loop.

Runs a full scan at the local times in config.AUTO_SCAN_SCHEDULE (Sydney times
follow daylight saving automatically), arms the best setups exactly like the
"Run Scan & Arm" button, and pushes a Telegram summary. The last run per slot
is stored in app_state so a relay restart never repeats or skips a scan; a slot
missed by more than CATCH_UP_MIN is skipped rather than run stale.

Signal-only: arming creates alerts; nothing is ever traded.
"""
from __future__ import annotations
import datetime as _dt
from zoneinfo import ZoneInfo
from config import AUTO_SCAN_SCHEDULE, AUTO_SCAN_PARAMS
from triggers import db as tdb
from utils import telegram
from utils.logger import get_logger

log = get_logger(__name__)
CATCH_UP_MIN = 90
_APP_URL = "https://quantcore.streamlit.app/scanner"


def _slot_time(tz: str, hhmm: str, now_utc: _dt.datetime) -> _dt.datetime:
    """Most recent occurrence (UTC) of local hh:mm at or before now."""
    if tz == "Australia/Sydney":                      # his own clock, wherever he is
        from config import home_tz
        tz = home_tz(now_utc)
    z = ZoneInfo(tz)
    local_now = now_utc.astimezone(z)
    h, m = map(int, hhmm.split(":"))
    t = local_now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t > local_now:
        t -= _dt.timedelta(days=1)
    return t.astimezone(_dt.timezone.utc)


def due(now_utc: _dt.datetime | None = None) -> list[tuple[str, _dt.datetime]]:
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    out = []
    for name, tz, hhmm in AUTO_SCAN_SCHEDULE:
        slot = _slot_time(tz, hhmm, now_utc)
        if now_utc - slot > _dt.timedelta(minutes=CATCH_UP_MIN):
            continue                                  # too late — don't run stale
        last = tdb.get_state(f"autoscan:{name}")
        if last and last >= slot.isoformat():
            continue                                  # already ran this slot
        out.append((name, slot))
    return out


def seconds_to_next(now_utc: _dt.datetime | None = None) -> float:
    """Seconds until the next scheduled slot (lets the monitor wake on time)."""
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    from config import BRIEF_SCHEDULE, DIGEST_SCHEDULE, DS4_SCHEDULE
    slots = ([(tz, hhmm) for _, tz, hhmm in AUTO_SCAN_SCHEDULE] + [BRIEF_SCHEDULE, *DIGEST_SCHEDULE]
             + list(DS4_SCHEDULE))
    nxt = min(_slot_time(tz, hhmm, now_utc) + _dt.timedelta(days=1) for tz, hhmm in slots)
    return max(0.0, (nxt - now_utc).total_seconds())


def _regime_score():
    try:
        from signals.aggregator import run_all
        return run_all().get("deployment_score")
    except Exception as exc:                          # noqa: BLE001
        log.warning("autoscan: macro score unavailable — %s", exc)
        return None


def _fmt(p):
    if p is None:
        return "—"
    return f"${p:,.2f}" if p >= 100 else (f"${p:.4f}" if p >= 0.01 else f"${p:.8f}".rstrip("0"))


def summary(name: str, res: dict, regime_score) -> str:
    from config import home_tz
    _z = home_tz()
    _n = _dt.datetime.now(ZoneInfo(_z))
    syd = _n.strftime("%a ") + _n.strftime("%-I:%M%p").lower()
    label = {"morning": "Morning scan", "close": "Daily-close scan", "arvo": "Afternoon scan"}.get(name, "Scan")
    lines = [f"🛰 <b>{label}</b> — {syd} {_z.split('/')[1]}"]
    if res.get("universe_empty"):
        n = res.get("universe_size") or 0
        lines.append("⚠️ <b>Scan saw no market data</b>: "
                     + (f"no candles loaded for any of {n} coins" if n else
                        f"the coin list ({res.get('source')}) came back empty")
                     + ". The exchange is probably unreachable from here. Nothing was "
                       "scanned; existing triggers are kept.")
    try:
        from utils import btc_regime
        r = btc_regime.get_btc_regime()
        lines.append(f"🧭 BTC {r['label']}" + (f" · deployment {regime_score:.0f}" if regime_score else ""))
    except Exception:                                 # noqa: BLE001
        pass
    if res.get("regime_blocked"):
        lines.append(f"⛔ Risk-off (deployment {res.get('regime_score', 0):.0f}) — nothing armed; "
                     "existing triggers kept.")
    elif res.get("longs_regime_blocked"):
        lines.append(f"⛔ Macro score {res.get('regime_score') or 0:.0f}: longs blocked, shorts still armed.")
    if res.get("btc_below_200d"):
        lines.append(f"⛔ No new longs: {res.get('long_gate_reason') or 'market trend is down'}. "
                     "Shorts still allowed. (Full-cycle backtest: this filter cut the worst "
                     "drawdown by ~44%.)")
    armed = res.get("armed") or []
    if res.get("slots_limited"):
        lines.append(f"🧱 {res.get('open_positions', 0)} positions already open (max "
                     f"{res.get('max_open')}), so at most {res.get('arm_slots', 0)} new "
                     "armed this scan: more same-way alts at once is one bigger bet, not "
                     "more diversification.")
    lines.append(f"\n<b>{res.get('actionable', 0)} valid setups → {len(armed)} armed</b>")
    for a in armed:
        arrow = "▲" if a["direction"] == "long" else "▼"
        lvl = a.get("level")
        how = "trailing stop" if a.get("trailing") else "take-profit at 3× risk"
        fire = (f"alerts if price goes {'above' if a['direction']=='long' else 'below'} {_fmt(lvl)}"
                if a.get("category") != "mean_reversion" else "alerts when the dip turns up")
        sp = a.get("stop_pct")
        lines.append(f"📡 {arrow} <b>{a['symbol'].replace('-USD','')}</b> {a['setup_label']} — "
                     f"{fire} · stop {sp:.0f}% below · {how}" if sp else
                     f"📡 {arrow} <b>{a['symbol'].replace('-USD','')}</b> {a['setup_label']} — {fire}")
    try:
        from utils import events
        flagged = [f"{a['symbol'].replace('-USD','')}: {events.coin_warning(a['symbol'], 7).splitlines()[0]}"
                   for a in armed if events.coin_warning(a["symbol"], 7)]
        if flagged:
            lines.append("\n⚠️ <b>Event risk on armed coins</b>\n" + "\n".join(flagged))
        mw = events.macro_warning(3)
        if mw:
            lines.append(mw)
    except Exception as exc:                          # noqa: BLE001
        log.debug("autoscan events failed: %s", exc)
    hs = res.get("held_status") or {}
    if hs:
        gone = [s.replace('-USD', '') for s, v in hs.items() if v["verdict"] == "gone"]
        ok = sum(1 for v in hs.values() if v["verdict"] == "valid")
        lines.append(f"\n📌 Open trades: {ok} ✅ still valid"
                     + (f" · ⚠️ setup gone: {', '.join(gone)}" if gone else ""))
    skipped = []
    if res.get("wide_stop_excluded"):
        skipped.append(f"{len(res['wide_stop_excluded'])} stop too wide")
    if res.get("crowded_excluded"):
        skipped.append(f"{len(res['crowded_excluded'])} crowded")
    if skipped:
        lines.append("🛡️ Skipped: " + " · ".join(skipped))
    try:
        from utils import bybit_eye
        line = bybit_eye.summary_line()
        if line:
            lines.append("\n" + line)
    except Exception as exc:                          # noqa: BLE001
        log.debug("autoscan bybit line failed: %s", exc)
    lines.append(f"\n<a href='{_APP_URL}'>Open scanner</a> · <i>Signal only — you execute.</i>")
    return "\n".join(lines)


def run_scan(name: str) -> dict:
    from triggers.scan import run_scan_and_arm
    p = AUTO_SCAN_PARAMS
    score = _regime_score()
    res = run_scan_and_arm(universe_size=100, top_n=p["top_n"], regime_score=score,
                           expiry_hours=p["expiry_hours"], min_vol_usd_m=p["min_vol_usd_m"],
                           source=p["source"], max_per_setup=max(2, p["top_n"] // 3),
                           max_stop_pct=p["max_stop_pct"])
    telegram.send_message(summary(name, res, score))
    return res


def _brief_due(now_utc=None):
    from config import BRIEF_SCHEDULE
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    slot = _slot_time(BRIEF_SCHEDULE[0], BRIEF_SCHEDULE[1], now_utc)
    if now_utc - slot > _dt.timedelta(minutes=CATCH_UP_MIN):
        return None
    last = tdb.get_state("brief:daily")
    return None if (last and last >= slot.isoformat()) else slot


DIGEST_CATCH_UP_MIN = 120    # a trade message may go out up to 2h late if the relay was down


def _digest_due(now_utc=None):
    """(state key, slot) of the trade message slot due now, if any."""
    from config import DIGEST_SCHEDULE
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    for tz, hhmm in DIGEST_SCHEDULE:
        slot = _slot_time(tz, hhmm, now_utc)
        if now_utc - slot > _dt.timedelta(minutes=DIGEST_CATCH_UP_MIN):
            continue
        key = f"digest:{hhmm}"
        last = tdb.get_state(key)
        if not (last and last >= slot.isoformat()):
            return key, slot
    return None


DS4_CATCH_UP_MIN = 90       # a 4h scan more than 90 min late is skipped (next bar is soon)
DS4_STATE = "autoscan:ds4"


def _ds4_due(now_utc=None):
    """The 4h scan slot (00:05, 04:05, ... UTC) due now, or None."""
    from config import DS4_SCHEDULE
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    if not DS4_SCHEDULE:
        return None
    slot = max(_slot_time(tz, hhmm, now_utc) for tz, hhmm in DS4_SCHEDULE)
    if now_utc - slot > _dt.timedelta(minutes=DS4_CATCH_UP_MIN):
        return None
    last = tdb.get_state(DS4_STATE)
    return None if (last and last >= slot.isoformat()) else slot


DS4_EARLY_MAX_MIN = 20      # pre-run only within 20 min of the 4h close (message <= ~25 min late)
DS4_SETTLE_S = 60           # let the exchange finalise the bar that just closed


def _ds4_slot_for_boundary(now_utc):
    """(4h boundary at or before now, DS4 slot of the bar that closed there) or None."""
    from config import DS4_SCHEDULE
    if not DS4_SCHEDULE:
        return None
    b = now_utc.replace(minute=0, second=0, microsecond=0)
    b -= _dt.timedelta(hours=b.hour % 4)
    for tz, hhmm in DS4_SCHEDULE:
        if tz != "UTC":
            continue
        h, m = map(int, hhmm.split(":"))
        if h == b.hour:
            return b, b.replace(minute=m)
    return None


def _ds4_before_message(now_utc=None, sleep=None) -> None:
    """A trade message slot that lands on a 4h close (AEDT: 7am = 20:00 UTC, 7pm = 08:00
    UTC) would otherwise go out minutes BEFORE the :05 DS4 scan of that bar, making its
    fires wait 8 to 12h. When a message is due and that bar's DS4 scan has not run, run it
    now (marking its slot, so the :05 run is skipped) and fire what it armed, so the
    message carries them, as the research entered at that slot. Never raises; skipped more
    than DS4_EARLY_MAX_MIN after the close, so the message is never held long."""
    import time
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    try:
        bs = _ds4_slot_for_boundary(now_utc)
        if not bs:
            return
        boundary, slot = bs
        if now_utc - boundary > _dt.timedelta(minutes=DS4_EARLY_MAX_MIN):
            return
        last = tdb.get_state(DS4_STATE)
        if last and last >= slot.isoformat():
            return                                    # this bar was already scanned
        wait = (boundary + _dt.timedelta(seconds=DS4_SETTLE_S) - now_utc).total_seconds()
        if wait > 0:
            (sleep or time.sleep)(min(wait, DS4_SETTLE_S))
        tdb.set_state(DS4_STATE, slot.isoformat())
    except Exception as exc:                          # noqa: BLE001
        log.error("ds4: early check failed — %s", exc)
        return
    try:
        from triggers.scan4h import run_ds4_scan
        res = run_ds4_scan()
        ids = {a["id"] for a in res.get("armed") or []}
        log.info("ds4: early run for the %s message slot, %d armed", boundary.isoformat(), len(ids))
        if ids:
            import monitor
            s = monitor.poll_once(track=False, only_ids=ids)
            log.info("ds4: early fire pass: %d fired", s.get("fired", 0))
    except Exception as exc:                          # noqa: BLE001
        log.error("ds4: early run failed — %s", exc)


def _run_ds4(now_utc=None) -> bool:
    """Distribution Short 4h scan, fully isolated: any error is logged (and told once a
    day on Telegram) and never reaches the daily scans, the trade messages or the poll."""
    try:
        slot = _ds4_due(now_utc)
        if not slot:
            return False
        # Mark first: a crash mid scan must not retry a 500 coin download every poll.
        tdb.set_state(DS4_STATE, slot.isoformat())
    except Exception as exc:                          # noqa: BLE001
        log.error("ds4: schedule check failed — %s", exc)
        return False
    try:
        from triggers.scan4h import run_ds4_scan
        res = run_ds4_scan()
        log.info("ds4: slot %s, BTC %s, %d scanned, %d hit(s), %d armed", slot.isoformat(),
                 res.get("btc"), res.get("scanned", 0), len(res.get("hits") or []),
                 len(res.get("armed") or []))
        return True
    except Exception as exc:                          # noqa: BLE001
        log.error("ds4: 4h scan failed — %s", exc)
        try:
            day = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
            if not tdb.get_state(f"ds4:fail_notice:{day}"):
                tdb.set_state(f"ds4:fail_notice:{day}", "1")
                telegram.send_message(f"⚠️ The 4 hour scan failed ({type(exc).__name__}). "
                                      "The daily scans and trade messages are not affected.")
        except Exception:                             # noqa: BLE001
            pass
        return False


def _grid_section() -> tuple[str, list]:
    """Grid ideas for this slot; ("", []) on any failure so the message still goes out."""
    try:
        from desk import grid_ideas
        return grid_ideas.section()
    except Exception as exc:                          # noqa: BLE001
        log.error("grid ideas failed — %s", exc)
        return "", []


def _legacy_sections(header: str | None = None) -> tuple:
    """The pre-team path (trade_digest.prepare + grid_ideas.section): the fallback when the
    team itself fails, so a message always goes out."""
    import trade_digest
    grid, gideas = _grid_section()                # built first: trade prices stay freshest
    msg, recs = trade_digest.prepare(header=header) if header else trade_digest.prepare()
    return msg, recs, grid, gideas


def _sections(header: str | None = None) -> tuple:
    """(trade text, recs, grid text, grid ideas) from the agent team. If the controller
    itself raises (each agent is already isolated inside it), the pre-team path runs."""
    try:
        from agents import team
        c = team.compose(header=header) if header else team.compose()
        return c.trades, c.recs, c.grid, c.grid_ideas
    except Exception as exc:                      # noqa: BLE001
        log.error("agent team failed, using the pre-team message path — %s", exc)
        try:                                      # one notice a day
            day = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
            if not tdb.get_state(f"team:fail_notice:{day}"):
                tdb.set_state(f"team:fail_notice:{day}", "1")
                telegram.send_message("⚠️ The agent team failed; trade messages today are built "
                                      "by the old path (no Sentinel). Tell Claude.")
        except Exception:                         # noqa: BLE001
            pass
        return _legacy_sections(header)


def _quiet() -> str:
    """The "nothing fits" line for an empty 3:30pm or 7pm message. "" if it can't be built."""
    try:
        from agents import team
        return team.last_quiet
    except Exception:                                 # noqa: BLE001
        return ""


def _grid_sent(ideas: list, status: str) -> None:
    try:
        from desk import grid_ideas
        grid_ideas.record(ideas, status)
    except Exception as exc:                          # noqa: BLE001
        log.error("grid ideas record failed — %s", exc)


def _pin_ideas(ideas: list, status: str) -> None:
    """Keep the newest ideas pinned: Overwatch sends far more messages, and he missed 15 ideas
    in 48 hours (27 Dec). Never raises."""
    if not ideas or status != "ok":
        return
    try:
        new, old = telegram.last_message_id, tdb.get_state("ideas:pinned")
        if telegram.pin(new, int(old) if old else None):
            tdb.set_state("ideas:pinned", str(new))
    except Exception as exc:                          # noqa: BLE001
        log.warning("could not pin the ideas — %s", exc)


IDEAS_NEXT = "🎯 Your trade ideas are in the next message."


def run_due() -> list[str]:
    """Run every scan slot (and the morning brief, and the trade messages) that's due now."""
    ran = []
    due_d = _digest_due()
    try:
        if due_d or _brief_due():
            _ds4_before_message()                     # isolated: never raises
    except Exception as exc:                          # noqa: BLE001
        log.error("ds4: pre message check failed — %s", exc)
    if due_d:
        dkey, dslot = due_d
        try:
            import trade_digest
            # The agent team (agents/team.py): specialists -> Sentinel -> Herald. Grid
            # agents hunt first so the trade prices stay freshest; trades lead the message.
            msg, recs, grid, gideas = _sections()
            msg = "\n\n".join(x for x in (msg, grid) if x) or _quiet()
            # Mark the slot first: whatever happens after the send, this slot never
            # sends twice. Only a definite send failure clears it for a retry.
            tdb.set_state(dkey, dslot.isoformat())
            status = trade_digest.deliver(msg, recs)
            log.info("digest %s: %d trade(s), %d skipped, status=%s", dkey,
                     sum(1 for r in recs if r[0] == "plan"), sum(1 for r in recs if r[0] == "skip"),
                     status)
            _pin_ideas(gideas, status)
            _grid_sent(gideas, status)
            if status in ("failed", "claim_failed"):
                tdb.delete_state(dkey)              # nothing went out: retry next poll
            else:
                ran.append("digest")
        except Exception as exc:                      # noqa: BLE001
            log.error("digest failed — %s", exc)
    slot = _brief_due()
    if slot:
        tdb.set_state("brief:daily", slot.isoformat())
        try:
            import morning_brief
            import trade_digest
            # 7am: new trades go inside the brief, grid ideas in their own pinned message
            # after it (they were lost at the bottom of the brief). If the send
            # fails their plans are not saved, so the 3:30pm message picks them up.
            dmsg, recs, grid, gideas = _sections(header="New trades")
            brief = morning_brief.build_brief(new_trades=dmsg, grid=IDEAS_NEXT if gideas else grid)
            # Plans are saved before the send (deliver), so a failure after the brief
            # goes out can't make the 3:30pm message repeat these trades.
            status = trade_digest.deliver(brief, recs)
            if status == "claim_failed":
                # Could not save the plans: send the brief without the trades so the
                # morning brief still arrives; the trades stay pending for 3:30pm.
                status = trade_digest.deliver(morning_brief.build_brief(new_trades="", grid=IDEAS_NEXT if gideas else grid), [])
            if gideas:
                gstatus = trade_digest.deliver(grid, [])
                if gstatus == "failed":               # surely not delivered: safe to try once more
                    gstatus = trade_digest.deliver(grid, [])
                _pin_ideas(gideas, gstatus)
                _grid_sent(gideas, gstatus)
            log.info("brief: status=%s, %d new trade(s)", status, sum(1 for r in recs if r[0] == "plan"))
            ran.append("brief")
        except Exception as exc:                      # noqa: BLE001
            log.error("brief failed — %s", exc)
    for name, slot in due():
        # Mark first so a crash mid-scan can't loop-retry a heavy scan every poll.
        tdb.set_state(f"autoscan:{name}", slot.isoformat())
        log.info("autoscan: running %s (slot %s)", name, slot.isoformat())
        try:
            res = run_scan(name)
            log.info("autoscan: %s armed %d of %d", name, len(res.get("armed") or []),
                     res.get("actionable", 0))
            ran.append(name)
        except Exception as exc:                      # noqa: BLE001
            log.error("autoscan: %s failed — %s", name, exc)
            telegram.send_message(f"⚠️ Auto-scan ({name}) failed: {exc}")
    # After the daily scans: they clear the armed set, so a DS4 arm made first would be
    # cancelled before the poll could fire it. Isolated: never raises.
    if _run_ds4():
        ran.append("ds4")
    return ran
