"""
Telegram alert channel — one-way push notifications to the user's phone.

Signal-only guardrail: this sends messages *to* the user; it never receives
commands, executes trades, or touches any exchange account. Uses a plain
requests call to the Bot API sendMessage endpoint (no heavy dependency).

Credentials come from .env via config (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).
If either is unset, send_message() is a graceful no-op (logs and returns False)
so the scanner/monitor run fine without Telegram configured.
"""
from __future__ import annotations
import requests
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from utils.logger import get_logger

log = get_logger(__name__)

_TIMEOUT = 10


def is_configured() -> bool:
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)


def split_text(text: str, limit: int = 3900) -> list[str]:
    """Split on blank lines (sections), then lines, so HTML tags stay whole."""
    parts, cur = [], ""
    for block in text.split("\n\n"):
        pieces = [block] if len(block) <= limit else block.split("\n")
        for p in pieces:
            sep = "\n\n" if p is block else "\n"
            if cur and len(cur) + len(sep) + len(p) > limit:
                parts.append(cur)
                cur = p[:limit]
            else:
                cur = f"{cur}{sep}{p}" if cur else p[:limit]
    if cur:
        parts.append(cur)
    return parts


def send_message(text: str, *, parse_mode: str = "HTML",
                 disable_preview: bool = True, buttons: list[str] | None = None) -> bool:
    """
    `buttons` shows one tap replies (their text comes back as a normal message).
    Send a message to the configured chat. Returns True on success, False on
    a no-op (unconfigured) or failure. Never raises.
    """
    if not is_configured():
        log.info("telegram: no-op (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID unset)")
        return False
    if len(text) > 4000:                  # Telegram's hard limit is 4096: send in parts
        ok = True
        for part in split_text(text):
            ok = send_message(part, parse_mode=parse_mode, disable_preview=disable_preview) and ok
        return ok
    url =f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": disable_preview,
    }
    if buttons == []:                     # clear any old buttons off his screen
        payload["reply_markup"] = {"remove_keyboard": True}
    if buttons:
        payload["reply_markup"] = {"keyboard": [[{"text": b} for b in buttons[i:i + 2]] for i in range(0, len(buttons), 2)],
                                   "one_time_keyboard": True, "resize_keyboard": True}
    try:
        r = requests.post(url, json=payload, timeout=_TIMEOUT)
        if r.status_code != 200:
            log.warning("telegram: sendMessage %d — %s", r.status_code, r.text[:200])
            # Safety net: a stray '<'/'>' in a dynamic value can break HTML parsing
            # (400 "can't parse entities"). Never lose an alert over formatting —
            # retry once as plain text with the markup stripped.
            if r.status_code == 400 and parse_mode:
                plain = _strip_tags(text)
                r2 = requests.post(url, json={
                    "chat_id": TELEGRAM_CHAT_ID, "text": plain,
                    "disable_web_page_preview": disable_preview,
                }, timeout=_TIMEOUT)
                if r2.status_code == 200:
                    log.info("telegram: delivered as plain text after HTML parse error")
                    return True
                log.warning("telegram: plain-text retry %d — %s", r2.status_code, r2.text[:200])
            return False
        return True
    except Exception as exc:                       # noqa: BLE001 — never raise into caller
        log.warning("telegram: send failed — %s", _safe(exc))
        return False


def _strip_tags(text: str) -> str:
    """Remove the small HTML subset we use (<b>…</b> etc.) and unescape entities,
    so a message that failed HTML parsing still reads cleanly as plain text."""
    import re, html
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text))


def _safe(exc) -> str:
    """Exception text with the bot token removed (requests puts the URL in it)."""
    txt = str(exc)
    return txt.replace(TELEGRAM_BOT_TOKEN, "<token>") if TELEGRAM_BOT_TOKEN else txt


def _failed_or_unknown(exc: Exception) -> str:
    """"failed" only when the request can't have reached Telegram (no connection was
    made); anything else (read timeout, connection dropped mid reply) is "unknown"."""
    txt = str(exc)
    if isinstance(exc, requests.exceptions.ConnectTimeout) or any(
            k in txt for k in ("NewConnectionError", "NameResolutionError", "Failed to resolve",
                               "Name or service not known", "Connection refused")):
        log.warning("telegram: could not connect — %s", _safe(exc))
        return "failed"
    log.warning("telegram: delivery unknown — %s", _safe(exc))
    return "unknown"


last_message_id: int | None = None          # of the last message that surely went out


def _note_id(r) -> None:
    global last_message_id
    try:
        last_message_id = r.json()["result"]["message_id"]
    except Exception:                              # noqa: BLE001
        last_message_id = None


def pin(message_id: int | None, old_id: int | None = None) -> bool:
    """Pin one message at the top of the chat (quietly) and unpin the one before. Never raises."""
    if not is_configured() or not message_id:
        return False
    base = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
    try:
        r = requests.post(f"{base}/pinChatMessage", json={"chat_id": TELEGRAM_CHAT_ID, "message_id": message_id,
                                                          "disable_notification": True}, timeout=_TIMEOUT)
        if r.status_code != 200:
            log.warning("telegram: pin %d — %s", r.status_code, r.text[:200])
            return False
        if old_id and old_id != message_id:
            requests.post(f"{base}/unpinChatMessage", json={"chat_id": TELEGRAM_CHAT_ID, "message_id": old_id}, timeout=_TIMEOUT)
        return True
    except Exception as exc:                       # noqa: BLE001
        log.warning("telegram: pin failed — %s", _safe(exc))
        return False


def send_message_status(text: str, *, parse_mode: str = "HTML",
                        disable_preview: bool = True) -> str:
    """Send once and say what happened: "ok" (delivered), "failed" (definitely not
    delivered, safe to retry) or "unknown" (the request may have reached Telegram, e.g. a
    read timeout, so a retry could send it twice). Never raises. Used where a repeat
    would be harmful (trade messages), so the caller can avoid a double send."""
    if not is_configured():
        return "failed"
    if len(text) > 4000:
        results = [send_message_status(p, parse_mode=parse_mode, disable_preview=disable_preview)
                   for p in split_text(text)]
        if all(r == "ok" for r in results):
            return "ok"
        if all(r == "failed" for r in results):
            return "failed"
        return "unknown"                      # part delivered: never resend the whole thing
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": parse_mode,
               "disable_web_page_preview": disable_preview}
    try:
        r = requests.post(url, json=payload, timeout=_TIMEOUT)
    except Exception as exc:                       # noqa: BLE001
        return _failed_or_unknown(exc)
    if r.status_code == 200:
        _note_id(r)
        return "ok"
    log.warning("telegram: sendMessage %d — %s", r.status_code, r.text[:200])
    if r.status_code == 400 and parse_mode:      # HTML parse error: one plain text retry
        try:
            r2 = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": _strip_tags(text),
                                          "disable_web_page_preview": disable_preview},
                               timeout=_TIMEOUT)
        except Exception as exc:                   # noqa: BLE001
            return _failed_or_unknown(exc)
        if r2.status_code == 200:
            _note_id(r2)
            return "ok"
        return "unknown" if r2.status_code >= 500 else "failed"
    if r.status_code >= 500:                     # a 502/504 can still have delivered it
        return "unknown"
    return "failed"


def send_test() -> bool:
    """Send a connectivity ping. Returns True if delivered."""
    return send_message(
        "✅ <b>QuantCore connected</b>\n"
        "Telegram alerts are wired up. You'll get scanner triggers here."
    )
