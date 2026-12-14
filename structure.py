"""
Market structure logic: pivot detection, Market Structure Break (MSB) with
momentum Z-score confirmation, Order Blocks with mitigation tracking, and
Fair Value Gap (FVG) / Inverted FVG (iFVG) detection.

Order block / MSB logic rebuilt from LuxAlgo's "Market Structure Break & OB
Probability Toolkit" and EmreKb's "Market Structure Break & Order Block"
Pine Script indicators — reimplemented in Python. Key improvements over a
naive displacement-based approach:
  1. Pivots use a confirmation lag (mirrors real-time behavior — a pivot
     at index i isn't "known" until PIVOT_LENGTH bars later).
  2. A break only counts as a genuine MSB if price momentum (z-score of
     close-to-close change vs its rolling mean/stdev) exceeds a threshold —
     this is the filter that cuts down false/duplicate signals.
  3. Once a pivot triggers an MSB, it is "consumed" (can't retrigger
     another MSB immediately), preventing repeat-fires off the same swing.
  4. Order blocks are tracked with proper mitigation: once price closes
     back through the zone, it's marked mitigated and no longer valid —
     this is what fixes the duplicate-setup bug from the original version.
"""

import numpy as np
import pandas as pd

import config


# ────────────────────────────────────────────────────────────
# PIVOT DETECTION (confirmed, with lag — mirrors ta.pivothigh/pivotlow)
# ────────────────────────────────────────────────────────────

def find_pivots(df, length=config.PIVOT_LENGTH):
    """
    Detects confirmed swing pivots. A pivot high/low at index i is only
    "known" starting at index i + length (confirmation lag), matching how
    ta.pivothigh/ta.pivotlow behave in Pine — avoids lookahead bias.

    Returns (pivot_highs, pivot_lows) — each a list of dicts:
        {index, confirmed_index, price}
    """
    highs = df["high"].values
    lows = df["low"].values
    n = len(df)

    pivot_highs = []
    pivot_lows = []

    for i in range(length, n - length):
        window_h = highs[i - length: i + length + 1]
        window_l = lows[i - length: i + length + 1]

        if highs[i] == window_h.max() and np.argmax(window_h) == length:
            pivot_highs.append({"index": i, "confirmed_index": i + length, "price": highs[i]})
        if lows[i] == window_l.min() and np.argmin(window_l) == length:
            pivot_lows.append({"index": i, "confirmed_index": i + length, "price": lows[i]})

    return pivot_highs, pivot_lows


def compute_momentum_zscore(df, length=config.MOMENTUM_LOOKBACK):
    """Adds a 'momentum_z' column: z-score of close-to-close change vs its rolling mean/stdev."""
    df = df.copy()
    change = df["close"].diff()
    avg = change.rolling(length).mean()
    std = change.rolling(length).std()
    df["momentum_z"] = (change - avg) / std
    return df


# ────────────────────────────────────────────────────────────
# MARKET STRUCTURE BREAK (MSB) + ORDER BLOCK DETECTION
# ────────────────────────────────────────────────────────────

def find_order_blocks(df, pivot_len=config.PIVOT_LENGTH,
                       msb_zscore=config.MSB_ZSCORE_THRESHOLD,
                       ob_scan_back=config.OB_SCAN_BACK):
    """
    Detects Market Structure Breaks (confirmed by momentum z-score) and the
    corresponding Order Block for each. Tracks mitigation (invalidation)
    for every OB going forward.

    Bullish MSB: close crosses above the last confirmed pivot high, with
                 momentum z-score > msb_zscore.
    Bearish MSB: close crosses below the last confirmed pivot low, with
                 momentum z-score < -msb_zscore.

    Order block candle: the last opposite-colored candle within
    `ob_scan_back` bars before the MSB candle.

    Mitigation: a bullish OB is mitigated the first time price's low
    breaches below the OB's bottom; a bearish OB is mitigated the first
    time price's high breaches above the OB's top.

    Returns a list of dicts:
        {index, msb_index, type, zone_high, zone_low, datetime,
         mitigated, mitigation_index}
    """
    df = compute_momentum_zscore(df, config.MOMENTUM_LOOKBACK)
    pivot_highs, pivot_lows = find_pivots(df, pivot_len)

    order_blocks = []
    last_ph = None
    last_pl = None
    ph_pointer = 0
    pl_pointer = 0

    for i in range(1, len(df)):
        while ph_pointer < len(pivot_highs) and pivot_highs[ph_pointer]["confirmed_index"] <= i:
            last_ph = pivot_highs[ph_pointer]
            ph_pointer += 1
        while pl_pointer < len(pivot_lows) and pivot_lows[pl_pointer]["confirmed_index"] <= i:
            last_pl = pivot_lows[pl_pointer]
            pl_pointer += 1

        row = df.iloc[i]
        prev = df.iloc[i - 1]
        z = row["momentum_z"]
        if pd.isna(z):
            continue

        is_msb_bull = (last_ph is not None and row["close"] > last_ph["price"]
                        and prev["close"] <= last_ph["price"] and z > msb_zscore)
        is_msb_bear = (last_pl is not None and row["close"] < last_pl["price"]
                       and prev["close"] >= last_pl["price"] and z < -msb_zscore)

        if not (is_msb_bull or is_msb_bear):
            continue

        # find the order block candle: last opposite-colored candle within ob_scan_back bars
        ob_idx = None
        for back in range(1, ob_scan_back + 1):
            j = i - back
            if j < 0:
                break
            candle = df.iloc[j]
            if is_msb_bull and candle["close"] < candle["open"]:
                ob_idx = j
                break
            if is_msb_bear and candle["close"] > candle["open"]:
                ob_idx = j
                break

        if ob_idx is not None:
            ob_candle = df.iloc[ob_idx]
            order_blocks.append({
                "index": ob_idx,
                "msb_index": i,
                "type": "bullish" if is_msb_bull else "bearish",
                "zone_high": ob_candle["high"],
                "zone_low": ob_candle["low"],
                "datetime": ob_candle["datetime"],
                "mitigated": False,
                "mitigation_index": None,
            })

        # consume the pivot so it can't immediately retrigger another MSB
        if is_msb_bull:
            last_ph = None
        else:
            last_pl = None

    # mitigation pass — scan forward from each OB's creation point
    for ob in order_blocks:
        for k in range(ob["msb_index"] + 1, len(df)):
            candle = df.iloc[k]
            if ob["type"] == "bullish" and candle["low"] < ob["zone_low"]:
                ob["mitigated"] = True
                ob["mitigation_index"] = k
                break
            if ob["type"] == "bearish" and candle["high"] > ob["zone_high"]:
                ob["mitigated"] = True
                ob["mitigation_index"] = k
                break

    return order_blocks


def get_trend_bias(df, pivot_len=config.PIVOT_LENGTH, msb_zscore=config.MSB_ZSCORE_THRESHOLD):
    """
    Returns the current trend bias ('bullish', 'bearish', or 'ranging') based
    on the direction of the most recent confirmed Market Structure Break.
    """
    obs = find_order_blocks(df, pivot_len, msb_zscore)
    if not obs:
        return "ranging"
    return obs[-1]["type"]


# ────────────────────────────────────────────────────────────
# FAIR VALUE GAP (FVG) + INVERTED FVG (iFVG) DETECTION
# (unchanged — this logic was already solid)
# ────────────────────────────────────────────────────────────

def find_fvgs(df):
    """
    Detects 3-candle Fair Value Gaps across the whole dataframe.
    Bearish FVG: candle1.low > candle3.high
    Bullish FVG: candle1.high < candle3.low
    Returns a list of dicts: {type, top, bottom, formed_index, reclaimed: False}
    """
    fvgs = []
    for i in range(2, len(df)):
        c1 = df.iloc[i - 2]
        c3 = df.iloc[i]

        if c1["low"] > c3["high"]:
            fvgs.append({
                "type": "bearish",
                "top": c1["low"],
                "bottom": c3["high"],
                "formed_index": i,
                "reclaimed": False,
                "reclaimed_index": None,
            })
        elif c1["high"] < c3["low"]:
            fvgs.append({
                "type": "bullish",
                "top": c3["low"],
                "bottom": c1["high"],
                "formed_index": i,
                "reclaimed": False,
                "reclaimed_index": None,
            })
    return fvgs


def check_ifvg_reclaims(df, fvgs, reclaim_pct=config.IFVG_RECLAIM_PCT):
    """
    Scans forward from each FVG's formation point and marks it as reclaimed
    (i.e. an Inverted FVG / iFVG) once a wick penetrates >= reclaim_pct into the gap,
    in the OPPOSITE direction of the original FVG. No expiry — scans to the end of df.
    Mutates and returns the fvgs list.
    """
    for fvg in fvgs:
        gap_size = fvg["top"] - fvg["bottom"]
        if gap_size <= 0:
            continue

        for i in range(fvg["formed_index"] + 1, len(df)):
            candle = df.iloc[i]

            if fvg["type"] == "bearish":
                penetration = (candle["high"] - fvg["bottom"]) / gap_size
                if penetration >= reclaim_pct:
                    fvg["reclaimed"] = True
                    fvg["reclaimed_index"] = i
                    break
            else:
                penetration = (fvg["top"] - candle["low"]) / gap_size
                if penetration >= reclaim_pct:
                    fvg["reclaimed"] = True
                    fvg["reclaimed_index"] = i
                    break

    return fvgs
