"""
Momentum candle analysis — tests the hypothesis:

  "A large 1M candle, when 5M and 15M market structure bias both align
   with its direction, rarely gets retested more than 50% before price
   continues."

Definitions (all tunable in config.py):
  - Momentum candle: 1M candle whose range exceeds MOMENTUM_CANDLE_MULT
    times the PREVIOUS 1M candle's range.
  - HTF alignment: 5M and 15M market structure bias (our existing MSB/
    order-block trend logic) BOTH match the momentum candle's direction,
    evaluated point-in-time (no lookahead).
  - Retest: within MOMENTUM_RETEST_LOOKAHEAD 1M candles afterward, a wick
    penetrates MOMENTUM_RETEST_PCT (default 50%) or more back into the
    momentum candle's high-low range.

Compares retest rate for ALIGNED vs UNALIGNED momentum candles — this
directly tests whether the alignment filter adds real predictive value,
not just whether momentum candles in general tend to hold.

Usage:
    python momentum_candle_analysis.py
"""

import asyncio

import pandas as pd

import config
from deriv_client import DerivClient
import indicators
import structure
import strategy_engine


def find_momentum_candles(df, mult=config.MOMENTUM_CANDLE_MULT):
    """
    Flags 1M candles whose range exceeds `mult` times the previous candle's
    range. Returns a list of dicts: {index, direction, high, low, datetime}
    """
    candles = []
    ranges = (df["high"] - df["low"]).values
    closes = df["close"].values
    opens = df["open"].values

    for i in range(1, len(df)):
        if ranges[i - 1] == 0:
            continue
        if ranges[i] > mult * ranges[i - 1]:
            direction = "bullish" if closes[i] >= opens[i] else "bearish"
            candles.append({
                "index": i,
                "direction": direction,
                "high": df.iloc[i]["high"],
                "low": df.iloc[i]["low"],
                "datetime": df.iloc[i]["datetime"],
            })
    return candles


def check_retest(df, candle_idx, direction, high, low, lookahead=config.MOMENTUM_RETEST_LOOKAHEAD,
                  retest_pct=config.MOMENTUM_RETEST_PCT):
    """
    Scans forward from the momentum candle for a wick retracing retest_pct%
    or more back into its range. Returns (retested: bool, candles_until: int|None)
    """
    candle_range = high - low
    if candle_range <= 0:
        return False, None

    if direction == "bullish":
        retest_level = high - (retest_pct * candle_range)  # pulling back DOWN from the high
    else:
        retest_level = low + (retest_pct * candle_range)   # pulling back UP from the low

    end = min(candle_idx + 1 + lookahead, len(df))
    for j in range(candle_idx + 1, end):
        row = df.iloc[j]
        if direction == "bullish" and row["low"] <= retest_level:
            return True, j - candle_idx
        if direction == "bearish" and row["high"] >= retest_level:
            return True, j - candle_idx

    return False, None


async def run_analysis():
    client = DerivClient()
    print(f"Connecting to Deriv (symbol={config.SYMBOL})...")
    await client.connect()

    print("Fetching 1M, 5M, 15M candles...")
    df_1m = await client.get_historical_candles_paginated(config.SYMBOL, config.TF_1M, total_count=config.BACKTEST_CANDLE_COUNT)
    df_5m = await client.get_historical_candles_paginated(config.SYMBOL, config.TF_5M, total_count=config.BACKTEST_CANDLE_COUNT)
    df_15m = await client.get_historical_candles_paginated(config.SYMBOL, config.TF_15M, total_count=config.BACKTEST_CANDLE_COUNT)
    await client.close()

    print(f"  1M candles: {len(df_1m)} (~{len(df_1m)/1440:.1f} days)")
    print(f"  5M candles: {len(df_5m)} (~{len(df_5m)*5/1440:.1f} days)")
    print(f"  15M candles: {len(df_15m)} (~{len(df_15m)*15/1440:.1f} days)")

    print("\nComputing 5M/15M market structure bias (MSB/order-block based)...")
    order_blocks_5m = structure.find_order_blocks(df_5m)
    order_blocks_15m = structure.find_order_blocks(df_15m)

    print(f"Finding momentum candles (range > {config.MOMENTUM_CANDLE_MULT}x previous candle)...")
    momentum_candles = find_momentum_candles(df_1m)
    print(f"Found {len(momentum_candles)} momentum candles.\n")

    results = []
    for mc in momentum_candles:
        bias_5m = strategy_engine.get_trend_bias_at_time(order_blocks_5m, df_5m, mc["datetime"])
        bias_15m = strategy_engine.get_trend_bias_at_time(order_blocks_15m, df_15m, mc["datetime"])
        aligned = (bias_5m == mc["direction"]) and (bias_15m == mc["direction"])

        retested, candles_until = check_retest(df_1m, mc["index"], mc["direction"], mc["high"], mc["low"])

        results.append({
            "datetime": mc["datetime"],
            "direction": mc["direction"],
            "bias_5m": bias_5m,
            "bias_15m": bias_15m,
            "aligned": aligned,
            "retested_50pct": retested,
            "candles_until_retest": candles_until,
        })

    results_df = pd.DataFrame(results)

    print("=== OVERALL ===")
    print(f"Total momentum candles: {len(results_df)}")
    overall_retest_rate = results_df["retested_50pct"].mean() * 100
    print(f"Retest rate (all momentum candles, regardless of alignment): {overall_retest_rate:.1f}%")

    aligned_df = results_df[results_df["aligned"]]
    unaligned_df = results_df[~results_df["aligned"]]

    print(f"\n=== ALIGNED (5M & 15M bias match 1M direction) — n={len(aligned_df)} ===")
    if len(aligned_df) > 0:
        aligned_retest_rate = aligned_df["retested_50pct"].mean() * 100
        print(f"Retest rate: {aligned_retest_rate:.1f}%")
        held = aligned_df[~aligned_df["retested_50pct"]]
        print(f"Held (never retested 50%+): {len(held)}/{len(aligned_df)} ({100-aligned_retest_rate:.1f}%)")
    else:
        print("No aligned momentum candles found in this dataset.")

    print(f"\n=== UNALIGNED — n={len(unaligned_df)} ===")
    if len(unaligned_df) > 0:
        unaligned_retest_rate = unaligned_df["retested_50pct"].mean() * 100
        print(f"Retest rate: {unaligned_retest_rate:.1f}%")

    if len(aligned_df) > 0 and len(unaligned_df) > 0:
        print(f"\n=== COMPARISON ===")
        diff = unaligned_retest_rate - aligned_retest_rate
        print(f"Aligned retest rate is {diff:.1f} percentage points LOWER than unaligned"
              if diff > 0 else
              f"Aligned retest rate is {-diff:.1f} percentage points HIGHER than unaligned (opposite of hypothesis)")

    csv_path = "momentum_candle_analysis.csv"
    results_df.to_csv(csv_path, index=False)
    print(f"\nFull results written to {csv_path}")
    print(f"\n(Current settings: MOMENTUM_CANDLE_MULT={config.MOMENTUM_CANDLE_MULT}, "
          f"MOMENTUM_RETEST_LOOKAHEAD={config.MOMENTUM_RETEST_LOOKAHEAD}, "
          f"MOMENTUM_RETEST_PCT={config.MOMENTUM_RETEST_PCT} — adjust in config.py and re-run to calibrate.)")


if __name__ == "__main__":
    asyncio.run(run_analysis())
