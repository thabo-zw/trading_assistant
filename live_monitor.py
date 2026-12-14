"""
Live monitor — PUSH SUBSCRIPTION version (replaces the polling workaround).

Built on Deriv's new public market-data websocket (no app_id needed, real
push subscriptions work here — see deriv_feed.py for details and the
evidence that led to this rewrite). Multi-symbol ready: add symbols to
config.ACTIVE_SYMBOLS, nothing else needs to change.

How it works:
  1. For each active symbol, pulls a warm-up window of recent historical
     candles (one-shot, via DerivClient) so EMA/VWAP/convergence have
     enough history from the start.
  2. Opens ONE websocket connection (DerivCandleFeed) and subscribes to
     ALL active symbols on it.
  3. Deriv pushes a new candle the moment each one closes (see deriv_feed.py
     for the exact mechanism) — no polling delay, no guessing.
  4. Each closed candle is appended to that symbol's rolling dataframe,
     indicators recomputed, checked for cross/convergence events, and any
     event triggers a real Telegram alert.
  5. Reconnects automatically (exponential backoff, capped) if the
     connection drops for any reason.

Also logs every closed candle's full indicator values per symbol to CSV —
useful both for your own review and for cross-checking against backtest.py.

Runs until you stop it (Ctrl+C).

Usage:
    python live_monitor.py
"""

import asyncio
import logging
import os
import sys
from datetime import datetime, timezone

import pandas as pd

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

import config
from deriv_client import DerivClient
from deriv_feed import DerivCandleFeed
import indicators
import strategy_engine
from telegram_alert import send_telegram_message, format_cross_alert, format_convergence_alert

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("live_monitor.log")],
)
logger = logging.getLogger("main")

# symbol -> rolling indicator-annotated dataframe
symbol_data = {}


def check_latest_candle_for_events(df):
    """Runs cross/convergence detection, returns only events on the LAST row of df."""
    last_index = len(df) - 1
    events = []
    for c in strategy_engine.find_ema_vwap_crosses(df):
        if c["index"] == last_index:
            events.append({"kind": "cross", **c})
    for c in strategy_engine.find_convergence_alerts(df):
        if c["index"] == last_index:
            events.append({"kind": "convergence", **c})
    return events


async def warm_up_symbol(symbol):
    """One-shot historical pull, own short-lived connection."""
    client = DerivClient()
    await client.connect()
    df = await client.get_historical_candles(symbol, config.TF_5M, count=config.LIVE_WARMUP_CANDLE_COUNT)
    await client.close()
    df = indicators.add_ema(df)
    df = indicators.add_session_vwap(df)
    return df


async def handle_new_candle(symbol, candle):
    df = symbol_data[symbol]

    new_row = pd.DataFrame([{
        "epoch": candle["epoch"],
        "datetime": pd.to_datetime(candle["epoch"], unit="s"),
        "open": candle["open"],
        "high": candle["high"],
        "low": candle["low"],
        "close": candle["close"],
    }])
    df = pd.concat([df, new_row], ignore_index=True)
    # Trim on SESSION boundaries, not raw row count — cutting mid-session
    # would corrupt VWAP for the remainder of that session (see
    # indicators.trim_to_complete_sessions for why). Keeping the last 6
    # sessions is comfortably more than enough for EMA/VWAP/convergence
    # while still bounding memory for a long-running process.
    df = indicators.trim_to_complete_sessions(df, keep_last_n_sessions=6)

    df = indicators.add_ema(df)
    df = indicators.add_session_vwap(df)
    symbol_data[symbol] = df

    latest = df.iloc[-1]
    logger.info(f"[{symbol}] Candle closed: {latest['datetime']} — close={latest['close']:.4f} "
                f"ema={latest['ema']:.4f} vwap_upper_1={latest['vwap_upper_1']:.4f} vwap_lower_1={latest['vwap_lower_1']:.4f}")

    # log full indicator values for this candle, per symbol
    log_path = f"live_indicator_log_{symbol}.csv"
    log_row = pd.DataFrame([{
        "datetime": latest["datetime"],
        "close": latest["close"],
        "ema": latest["ema"],
        "vwap": latest["vwap"],
        "vwap_upper_1": latest["vwap_upper_1"],
        "vwap_lower_1": latest["vwap_lower_1"],
        "candles_since_session_start": latest.get("candles_since_session_start"),
    }])
    write_header = not os.path.exists(log_path)
    log_row.to_csv(log_path, mode="a", header=write_header, index=False)

    events = check_latest_candle_for_events(df)
    for event in events:
        if event["kind"] == "cross":
            message = format_cross_alert(
                direction=event["direction"], symbol=symbol, timeframe="5M",
                price=latest["close"], timestamp=latest["datetime"],
                candles_since_session_start=event.get("candles_since_session_start"),
            )
        else:
            message = format_convergence_alert(
                direction=event["direction"], symbol=symbol, timeframe="5M",
                price=latest["close"], timestamp=latest["datetime"],
                gap=event["gap"], avg_range=event["avg_range"],
            )
        logger.info(f"  -> ALERT: [{symbol}] {event['kind']} ({event['direction']})")
        send_telegram_message(message)


async def heartbeat():
    """
    Periodic status check — sent to Telegram, not just the console, so a
    silently stuck connection (process still running, but no fresh candles
    actually arriving) doesn't go unnoticed just because nobody's watching
    the terminal.
    """
    start_time = datetime.now(timezone.utc)
    while True:
        await asyncio.sleep(config.HEARTBEAT_TELEGRAM_INTERVAL_SECONDS)

        now = datetime.now(timezone.utc)
        uptime = now - start_time
        uptime_str = f"{int(uptime.total_seconds() // 3600)}h {int((uptime.total_seconds() % 3600) // 60)}m"

        lines = [f"*Heartbeat* — uptime {uptime_str}\n"]
        any_stale = False

        for symbol in config.ACTIVE_SYMBOLS:
            df = symbol_data.get(symbol)
            if df is None or len(df) == 0:
                lines.append(f"⚠️ {symbol}: no data received yet")
                any_stale = True
                continue

            last_candle_time = df.iloc[-1]["datetime"]
            if last_candle_time.tzinfo is None:
                last_candle_time = last_candle_time.tz_localize("UTC")
            minutes_since = (now - last_candle_time).total_seconds() / 60

            if minutes_since > config.STALE_CANDLE_THRESHOLD_MINUTES:
                lines.append(f"⚠️ {symbol}: last candle {minutes_since:.0f} min ago (STALE — check connection)")
                any_stale = True
            else:
                lines.append(f"✅ {symbol}: last candle {minutes_since:.0f} min ago")

        message = "\n".join(lines)
        logger.info(f"Sending heartbeat (stale_detected={any_stale})")
        send_telegram_message(message)


async def console_heartbeat():
    """Frequent, console/log-only pulse — separate from the Telegram heartbeat, just to show the terminal is alive."""
    while True:
        await asyncio.sleep(300)
        logger.info("Heartbeat (console): still connected, waiting for next candle close...")


async def run_feed_once():
    """One connect->subscribe->listen cycle. Raises if the connection drops."""
    feed = DerivCandleFeed(config.DERIV_WS_URL, on_new_candle=handle_new_candle)
    await feed.connect()

    for symbol in config.ACTIVE_SYMBOLS:
        await feed.subscribe_candles(symbol, config.TF_5M)

    logger.info(f"Live monitor running for: {config.ACTIVE_SYMBOLS}")
    try:
        await feed.listen()
    finally:
        await feed.close()


async def run_live_monitor():
    print(f"[{datetime.now(timezone.utc)}] Warming up {len(config.ACTIVE_SYMBOLS)} symbol(s): {config.ACTIVE_SYMBOLS}")
    for symbol in config.ACTIVE_SYMBOLS:
        df = await warm_up_symbol(symbol)
        symbol_data[symbol] = df
        print(f"  {symbol}: {len(df)} candles loaded, most recent {df.iloc[-1]['datetime']}")

    print(f"\nGoing live. Watching for candle closes across {len(config.ACTIVE_SYMBOLS)} symbol(s)... (Ctrl+C to stop)\n")

    asyncio.create_task(heartbeat())
    asyncio.create_task(console_heartbeat())

    backoff = 5
    max_backoff = 300
    while True:
        try:
            await run_feed_once()
            logger.warning("Feed loop ended without error. Reconnecting...")
        except KeyboardInterrupt:
            print("\nStopped by user.")
            break
        except Exception as e:
            logger.error(f"Feed disconnected/errored: {e!r}. Reconnecting in {backoff}s...")

        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, max_backoff)


if __name__ == "__main__":
    asyncio.run(run_live_monitor())
