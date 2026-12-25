from __future__ import annotations
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env", override=True)
DATA_DIR = ROOT_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

DB_PATH = DATA_DIR / "trading.db"
CACHE_PATH = DATA_DIR / "analyst_cache.db"

def _secret(key: str, default: str = "") -> str:
    """Config value from the environment first (.env locally, secrets in GitHub
    Actions), then Streamlit Cloud's st.secrets. This one helper lets the exact
    same code run locally, in the Actions cron, and on Streamlit Community Cloud
    — where secrets arrive via st.secrets, not os.environ. Streamlit is imported
    lazily and guarded, so the monitor/brief never pay for it."""
    v = os.getenv(key, "")
    if v:
        return v
    import sys
    if "streamlit" not in sys.modules:    # CLI/cron (monitor, brief): no st.secrets
        return default
    try:
        import streamlit as st            # only present/needed on the UI host
        return str(st.secrets.get(key, default))
    except Exception:
        return default


ANTHROPIC_API_KEY: str = _secret("ANTHROPIC_API_KEY")
FRED_API_KEY: str = _secret("FRED_API_KEY")
TELEGRAM_BOT_TOKEN: str = _secret("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID: str = _secret("TELEGRAM_CHAT_ID")

# Supabase (shared state for cloud/laptop). When both are set, the triggers/
# watchlist store uses Supabase instead of the local SQLite file — this is what
# lets GitHub Actions run the monitor 24/7 against the same data the app writes.
SUPABASE_URL: str = _secret("SUPABASE_URL")
SUPABASE_KEY: str = _secret("SUPABASE_KEY")

CLAUDE_MODEL = "claude-sonnet-4-6"

# Crypto macro-gate signal weights (normalised automatically by the aggregator).
# The deployment score answers: "should I deploy capital into crypto right now?"
# Primary trend/health signals weighted at 1.0; positioning/sentiment at 0.8;
# rotation and macro-backdrop at 0.6. Tunable via the What-If sliders on page 1.
SIGNAL_WEIGHTS = {
    "crypto_momentum": 1.00,   # BTC golden cross + 3M/12-1 momentum — trend backbone
    "crypto_breadth":  1.00,   # % of top coins above their 50-DMA — market health
    "total_mcap":      1.00,   # total market-cap trend vs its MA — expansion/contraction
    "m2_growth":       0.80,   # global M2 YoY (FRED) — liquidity, carried over
    "funding_regime":  0.80,   # perp funding across top coins — leverage / froth
    "fear_greed":      0.80,   # alternative.me Fear & Greed — sentiment (contrarian)
    "btc_dominance":   0.60,   # BTC vs alts rotation — risk appetite within crypto
    "dxy":             0.60,   # broad USD trend (FRED) — macro backdrop
}

# Deployment score thresholds
DEPLOY_THRESHOLDS = {
    "aggressive":  80,
    "moderate":    60,
    "cautious":    40,
    "avoid":        0,
}

# ── Position sizing / portfolio heat (Turtle-style total-risk cap) ────────────
# Each alert is sized to risk RISK_PER_TRADE_USD; the sum of risk still open
# across tracked trades may not exceed MAX_PORTFOLIO_RISK_USD. Correlated longs
# lose together, so this caps the damage of a market-wide drop.
# Manus's rules (8 Oct 2026): a $500 sleeve, every trade uses at least $50 of
# margin, and a stop may never lose more than 25% of that margin. So each trade
# risks $12.50 and leverage is set per trade so the stop costs <= $12.50
# (leverage = 25% / stop distance). Ten such trades = the whole sleeve, so the
# open-risk cap is 10 x $12.50 = $125.
def _num(name: str, default: float) -> float:
    """A numeric secret that can never break every page: "$150", "", or junk -> default."""
    raw = _secret(name)
    try:
        return float(str(raw).replace("$", "").replace(",", "").strip()) if raw not in (None, "") else float(default)
    except (TypeError, ValueError):
        return float(default)


SLEEVE_USD: float = _num("SLEEVE_USD", 300)   # 29 Oct 2026: $300 account
POSITION_MARGIN_USD: float = _num("POSITION_MARGIN_USD", 150)   # trader choice 29 Oct: $150 x 2 trades; 25% = $37.50 max loss each
MAX_LOSS_PCT_OF_MARGIN: float = _num("MAX_LOSS_PCT_OF_MARGIN", 25)
MAX_LEVERAGE: int = int(_num("MAX_LEVERAGE", 20))
RISK_PER_TRADE_USD: float = _num("RISK_PER_TRADE_USD",
                                     POSITION_MARGIN_USD * MAX_LOSS_PCT_OF_MARGIN / 100)
MAX_PORTFOLIO_RISK_USD: float = _num("MAX_PORTFOLIO_RISK_USD",
                                         SLEEVE_USD / POSITION_MARGIN_USD * RISK_PER_TRADE_USD)

# ── MEXC futures grid-bot suggestions (attached to every alert) ──────────────
GRID_MAX_LEVERAGE = 5        # hard cap, even when the math allows more
GRID_LIQ_BUFFER = 0.03       # liquidation must sit ≥3% beyond the stop-loss
GRID_MMR = 0.005             # maintenance margin rate used in the liq estimate
GUARD_SMALLCAP_MMR = 0.05    # guard's MMR for /guard checks: DOOD's live liq implied 5.74%

# ── Desk (multi agent review layer, desk/agents) ─────────────────────────────
# Veto only: reviews a signal AFTER scanner + guard, can shrink or skip, never add.
# Uses the Claude API (pay per token, separate from the Claude Pro plan).
# Off until Phase 0 is done: set the DESK_ENABLED secret to 1 to start shadow mode.
DESK_ENABLED: bool = str(_secret("DESK_ENABLED") or "0") in ("1", "true", "yes")
DESK_MODEL_FAST = "claude-haiku-5-5"   # analysts
DESK_MODEL_DEEP = "claude-haiku-5-5"   # bull, bear, trader, risk, PM (try Sonnet only if debates read shallow)
DESK_DEBATE_ROUNDS = 2
DESK_PROMPT_VERSION = "v1"             # bump when a prompt changes: resets that comparison
GRID_FEE_PCT = 0.02          # per-side fee % assumed per grid fill (limit orders)

# ── Automatic scans (run by the cloud monitor at these local times) ──────────
# (name, IANA timezone, "HH:MM"). "close" = just after the UTC daily candle close.
# Where he is: every "Australia/Sydney" slot below runs at the same local clock time there.
TRAVEL = [("2026-12-13", "2027-01-06", "Europe/Dublin")]       # (first day, last day, zone)


def home_tz(now=None) -> str:
    import datetime as _d
    day = (now or _d.datetime.now(_d.timezone.utc)).strftime("%Y-%m-%d")
    return next((z for a, b, z in TRAVEL if a <= day < b), "Australia/Sydney")


AUTO_SCAN_SCHEDULE = [
    ("morning", "Australia/Sydney", "06:50"),
    ("close",   "UTC",              "00:05"),
    ("arvo",    "Australia/Sydney", "15:00"),
]
# Distribution Short 4h (triggers/scan4h.py): 5 min after each 4h candle close (UTC).
# Arms quiet triggers only; the trade messages below deliver them.
DS4_SCHEDULE = [("UTC", f"{h:02d}:05") for h in range(0, 24, 4)]
# Morning brief, sent by the monitor at this local time (GitHub cron ran it ~3h late).
BRIEF_SCHEDULE = ("Australia/Sydney", "07:00")
# 22 Nov 2026: research alerts fire silently at the daily close (11am Sydney, in class)
# and go out in the next trade message with set and forget levels (trade_digest.py,
# research/ds_practical). The auto AI desk follow up message is off (/desk on demand).
# 24 Nov 2026: trades go out at 7am (inside the morning brief), 3:30pm and 7pm Sydney.
# Each new trade is sent once, in the first of these after it fires (fires are mostly
# 11am Sydney, so 3:30pm; the 6:51am scan's fires make the 7am brief). Tested delays:
# research/ds_practical 0h/6h/20h all hold (3:30pm = 4.5h, 7pm = 8h after 11am).
DIGEST_SCHEDULE = [("Australia/Sydney", "15:30"), ("Australia/Sydney", "19:00")]
QUIET_FIRE = True
DESK_AUTO_ON_ALERT = False
# Trading venue: Bybit USDT perpetuals (native SL/TP + trailing stops, shorts).
# Candles come from the perp market itself so levels match what you trade.
EXCHANGE = "bybit"
# Bybit native trailing stop for trailing setups. k_atr = trailing distance in
# ATRs (None = the setup's initial stop distance); activate_r = only start
# trailing once the trade is this many R in profit (0 = immediately).
# Set from research/bybit_trailing.py (Bybit trails off the best price, not closes).
# research/bybit_trailing.py (2020-2026, Bybit-style trail off the best price):
#   Breakdown Short 3.5xATR immediate PF 1.46->1.62 · Donchian 4.5xATR from +1R
#   1.32->1.47 · Squeeze 4.5xATR immediate 1.52->1.82 · Volume Breakout 6xATR
#   1.47->1.62 (2nd half < 1 in every variant — watch it) · RSL: no difference.
BYBIT_TRAIL = {
    "default":                   {"k_atr": None, "activate_r": 0.0},
    "Breakdown Short (55d low)": {"k_atr": 3.5,  "activate_r": 0.0},
    "Donchian Breakout (55d)":   {"k_atr": 4.5,  "activate_r": 1.0},
    "Squeeze Breakout":          {"k_atr": 4.5,  "activate_r": 0.0},
    "Volume Breakout":           {"k_atr": 6.0,  "activate_r": 0.0},
    # docs/edge_fix/shorts.md: Bybit style intrabar trail at 3.5 x the SIGNAL ATR
    # (the stored plan ATR), immediate. Before this entry paper tracking trailed
    # at the live stop distance, which equals 3.5 ATR only when entry = signal close.
    "Distribution Short":        {"k_atr": 3.5,  "activate_r": 0.0},
    # research/always_on: 3.5 x the 4h signal ATR, immediate.
    "Distribution Short 4h":     {"k_atr": 3.5,  "activate_r": 0.0},
}
# Setups retired by research: never armed, never in the validated set, still shown
# by the scanner for display. docs/edge_fix/shorts.md: Breakdown Short (55d low)
# produced 10 live-rule trades in 58 months (untestable) and the full rule has no
# edge (n 920, PF 1.04, +0.014R).
RETIRED_SETUPS = {"Breakdown Short (55d low)"}
# Setups validated by a separate research harness (docs/edge_fix/shorts.md: 1h
# Bybit style trail, 2R take profit, 50% stop cap, funding, survivor free). The
# weekly decay watch (revalidate.py) re-tests with the old daily per-bar harness,
# which models none of that, so for these a failing run is REPORTED on Telegram
# but never auto-deactivates; switch them off by hand (Validation page).
DECAY_WATCH_MANUAL_ONLY = {"Distribution Short", "Downtrend Bounce Fade", "Distribution Short 4h"}
# Entry drift bounds for the "enter now" research shorts (skills/new_setups.py),
# measured from the SIGNAL close: no entry after price fell more than DOWN % (the
# move already happened) or bounced more than UP % (docs/edge_fix/CHANGES.md).
ENTRY_DRIFT_DOWN_MAX_PCT = 3.0
ENTRY_DRIFT_UP_MAX_PCT = 3.0
# Basket risk guard (a risk rule, not an edge): at most this many NEW signals per
# Sydney day per direction are alerted as tradeable, counting all setups. Extra
# fires are still tracked as paper, labelled "basket cap" (forensics.md: 35 longs
# fired in 48 hours and moved as one bet; four DS fired on one night).
FIRE_CAP_PER_DIR_PER_DAY = 3
# Distribution Short 4h fires earlier in the Sydney day than daily Distribution Short
# (the stronger setup), so it may use at most this many of those short slots: one is
# always left for the daily setups. None = no separate limit.
DS4_LABEL = "Distribution Short 4h"
DS4_MAX_SHORTS_PER_DAY = 2
# Agent team (agents/, docs/AGENTS_TEAM.md): agents switched off BY HAND, e.g. the secret
# AGENTS_OFF="Tailwind,Tipover" (or app_state agents:off = ["Tailwind"]). Sentinel never
# switches an agent off by itself; a bad track record only marks its ideas paper only.
AGENTS_OFF: set = {s.strip() for s in str(_secret("AGENTS_OFF") or "").split(",") if s.strip()}
ENTRY_MAX_SLIP_PCT = 0.3       # don't chase more than this past the signal price
# Round-trip fees (entry + stop, taker) as % of the position, added to the stop
# distance with ENTRY_MAX_SLIP_PCT when choosing leverage, so the WORST allowed
# fill still loses at most MAX_LOSS_PCT_OF_MARGIN of the margin.
SIZING_FEE_PCT = 0.15
CANDLE_VENUE = "bybit"         # 22 Nov 2026: he trades on Bybit only (candles via MEXC perps on US hosts)
# Max 5 armed per scan (was 15): same-direction alts move together, so a big batch is one bet.
# At most this many positions open at once. Counts only trades you TOOK: paper
# signals you skipped no longer fill the book (fix (f), trade_flow.md). Same-direction alts move together, so more at
# once is one bigger bet. A scan arms at most (MAX_OPEN_POSITIONS - open) setups.
MAX_OPEN_POSITIONS = 10
# Live candles are MEXC perps (Bybit blocks the US host). MEXC volume is a median
# 13.4x below the Binance volume all research floors were measured on, so floors
# are divided by this factor live (docs/edge_fix/trade_flow.md, fix (e)).
LIVE_VOLUME_FACTOR = 13.4
AUTO_SCAN_PARAMS = {"source": "bybit_perps", "top_n": 5, "expiry_hours": 72,
                    "min_vol_usd_m": 0.5 / LIVE_VOLUME_FACTOR, "max_stop_pct": 25.0}
# Per-setup override of max_stop_pct. research/dist_wide_stops.py (2020-26):
# Distribution Short with a 25-50% stop did BETTER (PF 2.71, n 217) than with a
# tight one, and the 25% cap dropped ~16 of 19 signals on Oct 11-24. A wide stop
# just means a smaller position at 1x, so the loss stays at your max.
MAX_STOP_PCT_BY_SETUP = {"Distribution Short": 50.0,
                         # research/always_on kept stops between 1% and 60%
                         "Distribution Short 4h": 60.0}

# ── BTC regime veto hooks (v1 = WARNING only; both default off) ────────────────
# When flipped True later, the monitor will refuse to FIRE the relevant direction
# while BTC is in the adverse regime. Left off so the regime read is advisory.
BTC_REGIME_VETO      = False   # True → don't fire LONGS while BTC is RISK-OFF
# Longs only while BTC closes above its 200-day SMA — at arming AND at fire time.
# Backtest (research/garch_storm.py + regime test, 7,271 trades, 0.36% cost):
# total +717R → +810R, max drawdown −406R → −44R, worst month −224R → +27R.
# Every losing stretch came from buying alts while BTC was below its 200d.
BTC_200D_LONG_GATE   = True
# Full-cycle research (research/btc_filter_long.py + breadth_long.py, 2020-2026,
# 27k trades) superseded the 200d-only test: require BTC above its 200d AND 50d,
# AND >= ALT_BREADTH_MIN % of the breadth universe above its own 50d
# (utils/breadth.py). Max DD -2543R -> -1430R, total +2018R -> +2802R.
ALT_BREADTH_MIN      = 60.0
SHORT_VETO_IN_RISK_ON = False  # True → don't fire SHORTS while BTC is RISK-ON

# Analyst blender weights
QUANT_WEIGHT = 0.60
CLAUDE_WEIGHT = 0.40

# Lookback for signal calculations
LOOKBACK_DAYS = 252          # 1 trading year
LOOKBACK_DAYS_SHORT = 63     # 1 quarter

# Analyst quarters
ANALYST_QUARTERS = 8
TTM_LABEL = "TTM"

# Peer groups by sector (representative tickers)
PEER_GROUPS: dict[str, list[str]] = {
    "Technology":          ["AAPL", "MSFT", "GOOGL", "META", "NVDA"],
    "Financials":          ["JPM", "BAC", "GS", "MS", "WFC"],
    "Healthcare":          ["JNJ", "UNH", "PFE", "MRK", "ABBV"],
    "Consumer Discretionary": ["AMZN", "TSLA", "HD", "MCD", "NKE"],
    "Industrials":         ["CAT", "HON", "UPS", "MMM", "GE"],
    "Energy":              ["XOM", "CVX", "COP", "SLB", "EOG"],
    "Consumer Staples":    ["PG", "KO", "PEP", "COST", "WMT"],
    "Utilities":           ["NEE", "DUK", "SO", "D", "AEP"],
    "Real Estate":         ["AMT", "PLD", "CCI", "EQIX", "SPG"],
    "Materials":           ["LIN", "APD", "SHW", "FCX", "NEM"],
    "Communication":       ["GOOGL", "META", "NFLX", "DIS", "CMCSA"],
}

DARK_THEME_CSS = """
<style>
    [data-testid="stAppViewContainer"] { background-color: #0e1117; }
    [data-testid="stSidebar"] { background-color: #161b22; }
    .metric-card {
        background: #161b22;
        border: 1px solid #30363d;
        border-radius: 8px;
        padding: 16px;
        text-align: center;
    }
    .score-pill {
        display: inline-block;
        padding: 4px 12px;
        border-radius: 20px;
        font-weight: 700;
        font-size: 0.85rem;
    }
    .score-green  { background: #1a4731; color: #4ade80; }
    .score-yellow { background: #3d3500; color: #facc15; }
    .score-red    { background: #4a1515; color: #f87171; }
    .rank-up   { color: #4ade80; font-weight: 700; }
    .rank-down { color: #f87171; font-weight: 700; }
    .rank-flat { color: #94a3b8; }
    hr { border-color: #30363d; }
    /* Use the browser width: trim Streamlit's wide side-padding and cap content
       at a comfortable width so it fills large monitors without stretching. */
    .block-container, [data-testid="stMainBlockContainer"] {
        max-width: 1500px;
        padding-left: 2.5rem; padding-right: 2.5rem; padding-top: 2.5rem;
    }
</style>
"""
