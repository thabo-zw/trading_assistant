"""
Configuration for the trading strategy bot.
Secrets (Telegram token / chat ID) are read from a .env file.
Copy .env.example to .env and fill in your own values.
"""

import os

# Load secrets from a .env file (never committed to git)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── Deriv API ──────────────────────────────────────────────
# Switched to Deriv's NEW API public market-data endpoint. This is a genuine
# public/no-auth endpoint (confirmed working via real overnight run logs from
# the crt_monitor pilot project — real-time push subscription, no app_id or
# token needed, no permission restrictions like the shared legacy demo ID had).
# This replaces the polling workaround entirely.
DERIV_WS_URL = "wss://api.derivws.com/trading/v1/options/ws/public"
DERIV_APP_ID = "NOT_NEEDED_FOR_PUBLIC_DATA"   # kept for reference only, unused by this endpoint
DERIV_API_TOKEN = os.getenv("DERIV_API_TOKEN", "")   # only needed later for authenticated actions (placing trades)

# ── Symbols (multi-symbol ready) ───────────────────────────
# Add more synthetic indices here freely — the feed/strategy code is
# symbol-agnostic, this list is the only thing that needs to change.
ACTIVE_SYMBOLS = ["1HZ75V", "R_75", "R_50"]

# ── Symbol / Instrument ────────────────────────────────────
SYMBOL = "1HZ75V"               # Volatility 75 (1s) Index — Deriv's symbol code

# ── Timeframes (in seconds, Deriv's granularity units) ─────
TF_1M = 60
TF_5M = 300
TF_15M = 900
TF_1H = 3600
TF_4H = 14400

# ── Strategy Parameters (from Trading_Strategy_Specification.txt) ──
EMA_LENGTH = 9
VWAP_BAND_MULT = 1.0            # Band 1 = 1 std dev
SESSION_RESET_HOUR_UTC = 21      # VWAP session boundary — observed to match TradingView's
                                  # "Session" VWAP reset, which follows the traditional forex
                                  # broker convention of 5pm New York time (21:00 UTC during
                                  # US daylight saving / EDT). NOTE: New York shifts to EST
                                  # (UTC-5) outside DST, which would move this to 22:00 UTC —
                                  # worth re-checking against a winter-month chart if you want
                                  # this to stay accurate year-round.

SWING_LOOKBACK = 2              # legacy — kept for reference, no longer used by structure.py
DISPLACEMENT_MULT = 1.2         # legacy — no longer used by structure.py
DISPLACEMENT_LOOKBACK = 15      # legacy — no longer used by structure.py

# ── Market Structure Break (MSB) + Order Block (pivot-based, per LuxAlgo logic) ──
PIVOT_LENGTH = 7                # bars each side required to confirm a swing pivot
MSB_ZSCORE_THRESHOLD = 0.2      # momentum z-score must exceed this for a break to count as MSB (loosened — more candidates, manual review does the filtering)
MOMENTUM_LOOKBACK = 50          # bars used for the rolling mean/stdev of price change
OB_SCAN_BACK = 10               # max bars to look back for the order block candle
SETUP_SEARCH_WINDOW_15M = 200   # candles to search forward from OB creation for confluence (loosened — mitigation is informational only, not a hard cutoff)

# ── Convergence early-warning (5M) ──
CONVERGENCE_GAP_PCT = 0.25      # gap between EMA and VWAP band must be under 25% of recent avg candle range
CONVERGENCE_SHRINK_CANDLES = 3  # gap must have net-shrunk over this many candles
CONVERGENCE_RANGE_LOOKBACK = 20 # candles used to compute the average range for the gap threshold

PRICE_BREAK_CONFIRM_CANDLES = 2  # require this many consecutive closes beyond the VWAP band before counting it as a confirmed break (filters single-candle wick-throughs that immediately reverse)

IFVG_RECLAIM_PCT = 0.70         # wick must penetrate 70%+ into the FVG zone

HA_MAX_BODY_PCT = 0.30          # Heikin Ashi body must be < 30% of total range

RISK_REWARD_RATIO = 2.0         # 1:2 RR target

# ── Telegram ───────────────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")   # From @BotFather
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")       # Your chat ID (see getUpdates instructions)

# ── Backtest settings ──────────────────────────────────────
BACKTEST_CANDLE_COUNT = 5000    # how many historical candles to pull per timeframe
LIVE_WARMUP_CANDLE_COUNT = 300   # historical candles to preload before going live, so EMA/VWAP/convergence have enough history
LIVE_POLL_INTERVAL_SECONDS = 20  # legacy — no longer used now that live_monitor.py uses push subscriptions, kept for reference

# ── Heartbeat / stale-connection detection ──
HEARTBEAT_TELEGRAM_INTERVAL_SECONDS = 4 * 3600   # send a Telegram "still alive" status every 4 hours
STALE_CANDLE_THRESHOLD_MINUTES = 15               # candles should arrive every 5 min — flag as stale if none in 3x that

# ── Momentum candle analysis (1M, HTF-aligned) — tune these freely while calibrating ──
MOMENTUM_CANDLE_MULT = 2.0        # 1M candle range must exceed this multiple of the PREVIOUS 1M candle's range
MOMENTUM_RETEST_LOOKAHEAD = 5     # how many 1M candles forward to watch for a retest (tight window — scalping relevance)
MOMENTUM_RETEST_PCT = 0.50        # retest = wick penetrates this % into the momentum candle's range
