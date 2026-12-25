"""
The movers board read from Bybit itself, where he trades (25 Dec 2026).

Bybit blocks GitHub's US runners, so the board used MEXC prices and MEXC volume: CATI was
Bybit's top gainer with $44m traded while MEXC showed $3m, and the app never saw it. Now
the scanner asks the Supabase function bybit-board (Sydney) to read Bybit's public market
data and picks the result up from the bybit_board table. No key, no account, no orders.
"""
from __future__ import annotations

import datetime as dt
import time

import pandas as pd

from utils.logger import get_logger

log = get_logger(__name__)

FRESH_S = 180            # younger than this: use it as it is
WAIT_S = 50              # how long to wait for a refresh
USABLE_S = 1200          # older than this: refuse, the caller falls back to MEXC


def _age(row: dict | None, now: dt.datetime) -> float:
    if not row or not row.get("data_at"):
        return float("inf")
    return (now - dt.datetime.fromisoformat(row["data_at"].replace("Z", "+00:00"))).total_seconds()


def fetch(c=None, *, clock=None, sleep=time.sleep) -> dict:
    """The newest Bybit snapshot, refreshed first if it is not fresh. Raises if there is none."""
    clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
    if c is None:
        from utils.bybit_eye import _client
        c = _client()
    if c is None:
        raise RuntimeError("no database")

    def read():
        rows = c.table("bybit_board").select("data,data_at,error").eq("id", 1).execute().data
        return rows[0] if rows else None

    row = read()
    if _age(row, clock()) > FRESH_S:
        c.rpc("refresh_bybit_board", {}).execute()
        waited = 0
        while waited < WAIT_S:
            sleep(5)
            waited += 5
            row = read()
            if _age(row, clock()) <= FRESH_S:
                break
    if _age(row, clock()) > USABLE_S:
        raise RuntimeError(f"Bybit feed is old or missing ({(row or {}).get('error') or 'no answer'})")
    return row


def _df(bars) -> pd.DataFrame | None:
    if not bars:
        return None
    d = pd.DataFrame(bars, columns=["ts", "open", "high", "low", "close", "volume"])
    d["ts"] = pd.to_datetime(d["ts"], unit="ms")
    return d.set_index("ts").astype(float)


def inputs(data: dict) -> tuple[dict, dict]:
    """(tickers, candles) in the shape desk.movers.board already understands."""
    tickers, candles = {}, {}
    for r in data.get("rows") or []:
        b = r["base"]
        tickers[f"{b}/USDT:USDT"] = {"percentage": r["pct"], "quoteVolume": r["qv"], "last": r["last"]}
        candles[b] = _df(r.get("h1"))
        candles[b + "@4h"] = _df(r.get("h4"))
    return tickers, candles


def board(n: int, *, store_prefix: str = "movers_grid", store: bool = True, c=None) -> dict:
    """desk.movers.board on Bybit's own list, volume and candles."""
    from desk import movers
    row = fetch(c)
    tickers, candles = inputs(row["data"])
    at = dt.datetime.fromisoformat(row["data_at"].replace("Z", "+00:00")).replace(tzinfo=None)
    b = movers.board(n, tickers=tickers, candles=candles, store=store, store_prefix=store_prefix,
                     at=at)
    b["venue"], b["seen"] = "Bybit", row["data"].get("seen")
    return b
