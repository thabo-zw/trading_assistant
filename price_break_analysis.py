"""
Price-break lead-time analysis — loose vs. strict break definition.

Tests the hypothesis: when PRICE (candle close) breaks through a VWAP band,
does the EMA/VWAP cross reliably follow a few candles later?

Runs TWO versions and compares them directly:
  - LOOSE: a single candle closing beyond the band counts as a break
    (the original test — hit rate came back at 47.6%, too unreliable)
  - STRICT: requires N consecutive closes beyond the band before counting
    it as a confirmed break, filtering out one-candle blips that
    immediately reverse

This is standalone from backtest.py — a one-off analysis tool, not part
of the live alerting pipeline. Run it, review the printed comparison and
the CSV, and we'll decide together whether either version is reliable
enough to build into a new early-warning alert type.

Usage:
    python price_break_analysis.py
"""

import asyncio

import pandas as pd

import config
from deriv_client import DerivClient
import indicators


MAX_LOOKAHEAD_CANDLES = 20   # how far forward to search for the matching EMA cross
STRICT_CONFIRM_CANDLES = 2   # consecutive closes beyond the band required for a "strict" break


def find_price_breaks_loose(df):
    """Single candle closing beyond a VWAP band counts as a break (the original, unfiltered version)."""
    breaks = []
    for i in range(1, len(df)):
        prev = df.iloc[i - 1]
        curr = df.iloc[i]

        if prev["close"] >= prev["vwap_upper_1"] and curr["close"] < curr["vwap_upper_1"]:
            breaks.append({"index": i, "direction": "bearish", "range": curr["high"] - curr["low"]})

        if prev["close"] <= prev["vwap_lower_1"] and curr["close"] > curr["vwap_lower_1"]:
            breaks.append({"index": i, "direction": "bullish", "range": curr["high"] - curr["low"]})

    return breaks


def find_price_breaks_strict(df, confirm_candles=STRICT_CONFIRM_CANDLES):
    """
    Requires `confirm_candles` CONSECUTIVE closes beyond the band before
    flagging a break — filters out single-candle wicks/blips that
    immediately revert. Fires once per fresh breakout (resets once price
    closes back on the original side, so a later new breakout can fire again).
    """
    breaks = []
    bearish_streak = 0
    bullish_streak = 0
    bearish_fired = False
    bullish_fired = False

    for i in range(len(df)):
        curr = df.iloc[i]

        if curr["close"] < curr["vwap_upper_1"]:
            bearish_streak += 1
        else:
            bearish_streak = 0
            bearish_fired = False

        if bearish_streak == confirm_candles and not bearish_fired:
            breaks.append({"index": i, "direction": "bearish", "range": curr["high"] - curr["low"]})
            bearish_fired = True

        if curr["close"] > curr["vwap_lower_1"]:
            bullish_streak += 1
        else:
            bullish_streak = 0
            bullish_fired = False

        if bullish_streak == confirm_candles and not bullish_fired:
            breaks.append({"index": i, "direction": "bullish", "range": curr["high"] - curr["low"]})
            bullish_fired = True

    breaks.sort(key=lambda b: b["index"])
    return breaks


def find_ema_crosses(df):
    """Same EMA/VWAP-Band-1 cross logic as strategy_engine, kept local so this script is standalone."""
    crosses = []
    for i in range(1, len(df)):
        prev = df.iloc[i - 1]
        curr = df.iloc[i]
        if prev["ema"] >= prev["vwap_upper_1"] and curr["ema"] < curr["vwap_upper_1"]:
            crosses.append({"index": i, "direction": "bearish"})
        if prev["ema"] <= prev["vwap_lower_1"] and curr["ema"] > curr["vwap_lower_1"]:
            crosses.append({"index": i, "direction": "bullish"})
    return crosses


def analyze_breaks(df, breaks, ema_crosses, label):
    """Runs the lead-time analysis for a given set of breaks and prints a summary."""
    results = []
    for pb in breaks:
        match = None
        for ec in ema_crosses:
            if ec["direction"] == pb["direction"] and pb["index"] < ec["index"] <= pb["index"] + MAX_LOOKAHEAD_CANDLES:
                match = ec
                break
        delay = (match["index"] - pb["index"]) if match else None
        results.append({
            "datetime": df.iloc[pb["index"]]["datetime"],
            "direction": pb["direction"],
            "break_candle_range": pb["range"],
            "delay_candles": delay,
            "delay_minutes": delay * 5 if delay is not None else None,
            "followed_by_cross": delay is not None,
        })

    results_df = pd.DataFrame(results)
    hit_rate = results_df["followed_by_cross"].mean() * 100 if len(results_df) else 0

    print(f"\n=== {label} ===")
    print(f"Breaks found: {len(breaks)}")
    print(f"Hit rate: {hit_rate:.1f}% followed by a matching EMA cross within {MAX_LOOKAHEAD_CANDLES} candles ({MAX_LOOKAHEAD_CANDLES*5} min)")

    matched = results_df[results_df["followed_by_cross"]]
    if len(matched) > 0:
        print(f"Average delay: {matched['delay_candles'].mean():.1f} candles ({matched['delay_minutes'].mean():.0f} min)")
        print(f"Median delay: {matched['delay_candles'].median():.1f} candles ({matched['delay_minutes'].median():.0f} min)")
        correlation = matched["break_candle_range"].corr(matched["delay_candles"])
        print(f"Correlation between break-candle size and delay: {correlation:.3f}")

    return results_df


async def run_analysis():
    client = DerivClient()
    print(f"Connecting to Deriv (symbol={config.SYMBOL})...")
    await client.connect()

    print("Fetching historical 5M candles...")
    df = await client.get_historical_candles_paginated(config.SYMBOL, config.TF_5M, total_count=config.BACKTEST_CANDLE_COUNT)
    await client.close()

    print(f"  5M candles: {len(df)}")

    df = indicators.add_ema(df)
    df = indicators.add_session_vwap(df)

    ema_crosses = find_ema_crosses(df)
    print(f"EMA crosses found: {len(ema_crosses)}")

    loose_breaks = find_price_breaks_loose(df)
    strict_breaks = find_price_breaks_strict(df)

    loose_results = analyze_breaks(df, loose_breaks, ema_crosses, "LOOSE (single candle close)")
    strict_results = analyze_breaks(df, strict_breaks, ema_crosses,
                                     f"STRICT ({STRICT_CONFIRM_CANDLES} consecutive closes)")

    loose_results["definition"] = "loose"
    strict_results["definition"] = "strict"
    combined = pd.concat([loose_results, strict_results], ignore_index=True)
    csv_path = "price_break_analysis.csv"
    combined.to_csv(csv_path, index=False)
    print(f"\nFull results (both definitions) written to {csv_path}")


if __name__ == "__main__":
    asyncio.run(run_analysis())
