"""
Backtest runner — EMA/VWAP crossover + convergence early-warning alerts,
both scaled to 5M (down from 15M, per the delay-vs-noise tradeoff discussion:
5M cuts worst-case confirmation lag to 5 minutes without the whipsaw noise
1M would introduce).

Two alert types:
  1. Convergence warning — EMA is closing in on a VWAP band, cross hasn't
     confirmed yet. Early heads-up, gives you leeway to start analysis.
  2. Confirmed cross — the actual EMA/VWAP-Band-1 crossover.

Usage:
    python backtest.py
"""

import asyncio

import pandas as pd

import config
from deriv_client import DerivClient
import indicators
import strategy_engine
from telegram_alert import send_telegram_message, format_cross_alert, format_convergence_alert


async def run_backtest():
    client = DerivClient()
    print(f"Connecting to Deriv (symbol={config.SYMBOL})...")
    await client.connect()

    print("Fetching historical 5M candles...")
    df_5m = await client.get_historical_candles_paginated(config.SYMBOL, config.TF_5M, total_count=config.BACKTEST_CANDLE_COUNT)
    await client.close()

    print(f"  5M candles: {len(df_5m)}")

    print("Calculating EMA/VWAP...")
    df_5m = indicators.add_ema(df_5m)
    df_5m = indicators.add_session_vwap(df_5m)

    print("Scanning for convergence warnings and confirmed crosses...")
    convergences = strategy_engine.find_convergence_alerts(df_5m)
    crosses = strategy_engine.find_ema_vwap_crosses(df_5m)

    # merge both alert types into one chronological stream for display
    events = []
    for c in convergences:
        events.append({"kind": "convergence", **c})
    for c in crosses:
        events.append({"kind": "cross", **c})
    events.sort(key=lambda e: e["index"])

    print(f"\nFound {len(convergences)} convergence warning(s) and {len(crosses)} confirmed cross(es).\n")

    for event in events:
        row = df_5m.iloc[event["index"]]
        if event["kind"] == "convergence":
            message = format_convergence_alert(
                direction=event["direction"],
                symbol=config.SYMBOL,
                timeframe="5M",
                price=row["close"],
                timestamp=row["datetime"],
                gap=event["gap"],
                avg_range=event["avg_range"],
            )
        else:
            message = format_cross_alert(
                direction=event["direction"],
                symbol=config.SYMBOL,
                timeframe="5M",
                price=row["close"],
                timestamp=row["datetime"],
                candles_since_session_start=event.get("candles_since_session_start"),
            )
        print(message)
        print("-" * 50)
        # Uncomment once you're happy with the signal quality:
        # send_telegram_message(message)

    # CSV export — much faster to skim/sort/filter in Excel than scrolling
    # through printed text one by one.
    csv_path = "cross_results.csv"
    rows = []
    for event in events:
        row = df_5m.iloc[event["index"]]
        rows.append({
            "datetime": row["datetime"],
            "kind": event["kind"],
            "direction": event["direction"],
            "price": row["close"],
            "candles_since_session_start": event.get("candles_since_session_start"),
            "gap": event.get("gap"),
        })
    pd.DataFrame(rows).to_csv(csv_path, index=False)
    print(f"\nAlso wrote all {len(events)} events to {csv_path} for easier review in Excel.")

    # Full per-candle indicator dump — for directly diffing against
    # live_monitor.py's live_indicator_log.csv at matching timestamps.
    indicator_dump_path = "backtest_indicator_dump.csv"
    df_5m[["datetime", "close", "ema", "vwap", "vwap_upper_1", "vwap_lower_1",
           "candles_since_session_start"]].to_csv(indicator_dump_path, index=False)
    print(f"Also wrote full indicator values to {indicator_dump_path} for debugging.")


if __name__ == "__main__":
    asyncio.run(run_backtest())
