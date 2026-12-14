"""
Strategy engine — combines EMA/VWAP trigger, 4H trend bias, 1H order blocks
(with mitigation tracking), iFVG confirmation, and HA entry signal into full
setup detection.

Key fix vs the first version: order blocks are now mitigation-aware (each
OB is only "active" between its creation and the bar where price
invalidates it). This closes the duplicate-signal bug where multiple
overlapping/stale zones all matched the same price event.
"""

import pandas as pd

import config
import indicators
import structure


def prepare_timeframe_data(df_15m, df_1h, df_4h):
    """Attaches all required indicators/structure to each timeframe's DataFrame."""
    df_15m = indicators.add_ema(df_15m)
    df_15m = indicators.add_session_vwap(df_15m)
    df_15m = indicators.add_heikin_ashi(df_15m)

    order_blocks = structure.find_order_blocks(df_1h)
    order_blocks_4h = structure.find_order_blocks(df_4h)

    fvgs_15m = structure.find_fvgs(df_15m)
    fvgs_15m = structure.check_ifvg_reclaims(df_15m, fvgs_15m)

    return {
        "df_15m": df_15m,
        "df_1h": df_1h,
        "df_4h": df_4h,
        "order_blocks": order_blocks,
        "order_blocks_4h": order_blocks_4h,
        "fvgs_15m": fvgs_15m,
    }


def get_trend_bias_at_time(order_blocks_4h, df_4h, target_datetime):
    """
    Returns the trend bias ('bullish', 'bearish', or 'ranging') as of a
    specific point in time — i.e. whatever the most recent confirmed 4H
    Market Structure Break was BEFORE target_datetime. This avoids the bug
    of stamping one single "current" bias onto every setup regardless of
    when it actually occurred.
    """
    applicable = [
        ob for ob in order_blocks_4h
        if df_4h.iloc[ob["msb_index"]]["datetime"] <= target_datetime
    ]
    if not applicable:
        return "ranging"
    return applicable[-1]["type"]


def find_ema_vwap_crosses(df_15m):
    """
    Returns a list of dicts marking every EMA/VWAP-Band-1 crossover event.
    direction: 'bearish' (EMA crosses down through vwap_upper_1)
               'bullish' (EMA crosses up through vwap_lower_1)
    """
    crosses = []
    for i in range(1, len(df_15m)):
        prev = df_15m.iloc[i - 1]
        curr = df_15m.iloc[i]

        if prev["ema"] >= prev["vwap_upper_1"] and curr["ema"] < curr["vwap_upper_1"]:
            crosses.append({
                "index": i,
                "direction": "bearish",
                "datetime": curr["datetime"],
                "candles_since_session_start": curr.get("candles_since_session_start"),
            })

        if prev["ema"] <= prev["vwap_lower_1"] and curr["ema"] > curr["vwap_lower_1"]:
            crosses.append({
                "index": i,
                "direction": "bullish",
                "datetime": curr["datetime"],
                "candles_since_session_start": curr.get("candles_since_session_start"),
            })

    return crosses


def find_convergence_alerts(df, gap_pct=config.CONVERGENCE_GAP_PCT,
                             shrink_candles=config.CONVERGENCE_SHRINK_CANDLES,
                             range_lookback=config.CONVERGENCE_RANGE_LOOKBACK):
    """
    Early-warning layer: flags when EMA is closing in on a VWAP band BEFORE
    the actual cross confirms — gives you leeway to start your analysis
    ahead of the confirmed signal.

    Fires when:
      - EMA hasn't crossed the band yet (gap > 0)
      - The gap is small relative to recent volatility (< gap_pct of the
        average candle range over range_lookback candles)
      - The gap has net-shrunk over the last `shrink_candles` candles
        (genuinely converging, not just briefly nearby)

    Only alerts on the FIRST candle a given approach meets these criteria
    (not every candle while still converging) — resets once the gap widens
    again or the actual cross occurs.

    Returns a list of dicts: {index, direction, datetime, gap, avg_range}
    """
    df = df.copy()
    df["range"] = df["high"] - df["low"]
    df["avg_range"] = df["range"].rolling(range_lookback).mean()
    df["gap_to_upper"] = df["ema"] - df["vwap_upper_1"]   # positive while EMA still above the band (pre bearish-cross), shrinks toward 0 as it approaches
    df["gap_to_lower"] = df["vwap_lower_1"] - df["ema"]   # positive while EMA still below the band (pre bullish-cross), shrinks toward 0 as it approaches

    alerts = []
    bearish_active = False
    bullish_active = False

    for i in range(shrink_candles, len(df)):
        avg_range = df.iloc[i]["avg_range"]
        if pd.isna(avg_range) or avg_range == 0:
            continue
        threshold = avg_range * gap_pct

        gap_upper_now = df.iloc[i]["gap_to_upper"]
        gap_upper_past = df.iloc[i - shrink_candles]["gap_to_upper"]
        is_converging_bearish = (
            gap_upper_now > 0 and gap_upper_now < threshold and gap_upper_now < gap_upper_past
        )
        if is_converging_bearish and not bearish_active:
            alerts.append({
                "index": i,
                "direction": "bearish",
                "datetime": df.iloc[i]["datetime"],
                "gap": gap_upper_now,
                "avg_range": avg_range,
            })
        bearish_active = is_converging_bearish

        gap_lower_now = df.iloc[i]["gap_to_lower"]
        gap_lower_past = df.iloc[i - shrink_candles]["gap_to_lower"]
        is_converging_bullish = (
            gap_lower_now > 0 and gap_lower_now < threshold and gap_lower_now < gap_lower_past
        )
        if is_converging_bullish and not bullish_active:
            alerts.append({
                "index": i,
                "direction": "bullish",
                "datetime": df.iloc[i]["datetime"],
                "gap": gap_lower_now,
                "avg_range": avg_range,
            })
        bullish_active = is_converging_bullish

    alerts.sort(key=lambda a: a["index"])
    return alerts


def price_in_zone(price, zone_low, zone_high, tolerance_pct=0.01):
    """Checks if a price sits within (or very near) a zone, with small tolerance."""
    tol = (zone_high - zone_low) * tolerance_pct if zone_high > zone_low else 0
    return (zone_low - tol) <= price <= (zone_high + tol)


def map_1h_index_to_15m(df_1h, df_15m, ob_1h_index):
    """
    Converts a 1H-timeframe candle index into the corresponding 15M index,
    by matching on datetime (nearest 15M candle at/after the 1H candle's time).
    Returns None if out of range.
    """
    target_time = df_1h.iloc[ob_1h_index]["datetime"]
    matches = df_15m.index[df_15m["datetime"] >= target_time]
    if len(matches) == 0:
        return None
    return matches[0]


def find_setups(prepared_data, symbol=config.SYMBOL):
    """
    Scans for full confluence setups across all rules. One setup per order
    block max (fixes the earlier duplicate-signal bug).

    Loosened matching (per user preference — over-flag rather than
    under-flag, since every setup is manually confirmed before entry):
      - OB mitigation is informational only (shown in the alert), not a
        hard cutoff for whether a cross/iFVG/HA can still match that zone.
      - All three confluence pieces (cross, iFVG reclaim, HA candle) just
        need to occur within a generous fixed window after the OB forms,
        rather than all being squeezed into the OB's own active window.
    """
    df_15m = prepared_data["df_15m"]
    df_1h = prepared_data["df_1h"]
    df_4h = prepared_data["df_4h"]
    order_blocks = prepared_data["order_blocks"]
    order_blocks_4h = prepared_data["order_blocks_4h"]
    fvgs_15m = prepared_data["fvgs_15m"]
    setups = []

    crosses = find_ema_vwap_crosses(df_15m)
    window = config.SETUP_SEARCH_WINDOW_15M

    for ob in order_blocks:
        direction = ob["type"]  # 'bullish' or 'bearish'

        ob_start_15m = map_1h_index_to_15m(df_1h, df_15m, ob["msb_index"])
        if ob_start_15m is None:
            continue
        ob_search_end = min(ob_start_15m + window, len(df_15m))

        # is there a matching-direction EMA/VWAP cross near this zone, within the search window?
        matching_crosses = [
            c for c in crosses
            if c["direction"] == direction and ob_start_15m <= c["index"] < ob_search_end
            and price_in_zone(df_15m.iloc[c["index"]]["close"], ob["zone_low"], ob["zone_high"])
        ]
        if not matching_crosses:
            continue
        cross = matching_crosses[0]
        cross_idx = cross["index"]

        # is there a reclaimed iFVG of matching direction within the search window?
        relevant_fvgs = [
            f for f in fvgs_15m
            if f["type"] == direction
            and f["reclaimed"]
            and f["reclaimed_index"] is not None
            and ob_start_15m <= f["reclaimed_index"] < ob_search_end
        ]
        if not relevant_fvgs:
            continue

        # find the first qualifying HA signal candle, at the zone, within the search window
        signal_row = None
        for i in range(cross_idx, ob_search_end):
            row = df_15m.iloc[i]
            if not price_in_zone(row["close"], ob["zone_low"], ob["zone_high"]):
                continue
            if not indicators.is_ha_doji_like(row):
                continue
            expected_color = "red" if direction == "bearish" else "green"
            if row["ha_color"] != expected_color:
                continue
            signal_row = row
            break

        if signal_row is None:
            continue

        entry_price = signal_row["close"]
        if direction == "bearish":
            stop_loss = signal_row["high"]
            risk = stop_loss - entry_price
            target = entry_price - (risk * config.RISK_REWARD_RATIO)
        else:
            stop_loss = signal_row["low"]
            risk = entry_price - stop_loss
            target = entry_price + (risk * config.RISK_REWARD_RATIO)

        if risk <= 0:
            continue

        trend_bias_at_setup = get_trend_bias_at_time(order_blocks_4h, df_4h, signal_row["datetime"])

        setups.append({
            "direction": direction,
            "symbol": symbol,
            "timeframe": "15M",
            "zone_high": ob["zone_high"],
            "zone_low": ob["zone_low"],
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "target": target,
            "timestamp": signal_row["datetime"],
            "trend_bias_4h": trend_bias_at_setup,
            "aligned_with_4h": (direction == trend_bias_at_setup),
            "ob_mitigated": ob["mitigated"],
        })

    return setups
