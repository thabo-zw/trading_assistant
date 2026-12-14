"""
Indicator calculations: EMA, session VWAP with deviation bands, Heikin Ashi.
Mirrors the logic of the uploaded Pine Scripts as closely as possible.
"""

import numpy as np
import pandas as pd

import config


def add_ema(df, length=config.EMA_LENGTH, price_col="close"):
    """Adds an 'ema' column to df (exponential moving average)."""
    df = df.copy()
    df["ema"] = df[price_col].ewm(span=length, adjust=False).mean()
    return df


def trim_to_complete_sessions(df, keep_last_n_sessions, reset_hour_utc=config.SESSION_RESET_HOUR_UTC):
    """
    Trims df down to only the last `keep_last_n_sessions` full VWAP sessions,
    cutting EXACTLY at session boundaries — never in the middle of one.

    This matters because add_session_vwap()'s cumulative calculation assumes
    each session's data starts from that session's TRUE beginning. A plain
    count-based truncation (e.g. "keep the last 600 rows") can slice a
    session in half, silently corrupting VWAP for the remainder of that
    session — wrong band positions, causing both false and missed
    cross/convergence signals. Use this instead of a blind row-count cut
    anywhere a long-running dataframe needs to be kept bounded.
    """
    if len(df) == 0:
        return df

    shifted = df["datetime"] - pd.Timedelta(hours=reset_hour_utc)
    session_dates = shifted.dt.date

    unique_sessions = sorted(session_dates.unique())
    if len(unique_sessions) <= keep_last_n_sessions:
        return df  # nothing to trim yet

    sessions_to_keep = set(unique_sessions[-keep_last_n_sessions:])
    keep_mask = session_dates.isin(sessions_to_keep)
    return df[keep_mask].reset_index(drop=True)


def add_session_vwap(df, band_mult=config.VWAP_BAND_MULT, reset_hour_utc=config.SESSION_RESET_HOUR_UTC):
    """
    Adds session-anchored VWAP + Band 1 (upper/lower, 1 std dev) columns.

    Session boundary is configurable via reset_hour_utc (default 21:00 UTC),
    NOT midnight UTC — this matches the actual VWAP reset observed on the
    TradingView chart, which follows the traditional forex "5pm New York"
    trading-day convention rather than a plain UTC calendar day. Getting
    this boundary right matters: an incorrect session split means our VWAP
    (and therefore every EMA/VWAP cross) silently diverges from what you
    see and manually verify on the actual chart.

    Requires df to have a 'datetime' column.
    Adds: vwap, vwap_upper_1, vwap_lower_1, candles_since_session_start
    """
    df = df.copy()
    # Shift timestamps back by reset_hour_utc before taking the date — this
    # makes each "session" span [reset_hour_utc, reset_hour_utc next day)
    # instead of the plain UTC calendar day.
    shifted = df["datetime"] - pd.Timedelta(hours=reset_hour_utc)
    df["session_date"] = shifted.dt.date
    df["typical_price"] = (df["high"] + df["low"] + df["close"]) / 3.0

    vwap_vals = []
    upper_vals = []
    lower_vals = []
    candles_since_start = []

    for _, session_group in df.groupby("session_date"):
        tp = session_group["typical_price"].values
        vol_proxy = np.ones(len(tp))  # tick/synthetic data has no real volume; use uniform weight
        cum_tp_vol = np.cumsum(tp * vol_proxy)
        cum_vol = np.cumsum(vol_proxy)
        vwap = cum_tp_vol / cum_vol

        # rolling std dev of price from vwap, cumulative within the session
        deviations = []
        running_sq_diff = 0.0
        for i in range(len(tp)):
            running_sq_diff += (tp[i] - vwap[i]) ** 2
            deviations.append(np.sqrt(running_sq_diff / (i + 1)))
        deviations = np.array(deviations)

        vwap_vals.extend(vwap.tolist())
        upper_vals.extend((vwap + deviations * band_mult).tolist())
        lower_vals.extend((vwap - deviations * band_mult).tolist())
        candles_since_start.extend(range(len(tp)))

    df["vwap"] = vwap_vals
    df["vwap_upper_1"] = upper_vals
    df["vwap_lower_1"] = lower_vals
    df["candles_since_session_start"] = candles_since_start
    df = df.drop(columns=["session_date", "typical_price"])
    return df


def add_heikin_ashi(df):
    """
    Adds Heikin Ashi columns: ha_open, ha_high, ha_low, ha_close, ha_body_pct, ha_color
    ha_body_pct = |ha_close - ha_open| / (ha_high - ha_low)   (0 if range is 0)
    ha_color = 'green' or 'red'
    """
    df = df.copy()
    ha_close = (df["open"] + df["high"] + df["low"] + df["close"]) / 4.0

    ha_open = [ (df["open"].iloc[0] + df["close"].iloc[0]) / 2.0 ]
    for i in range(1, len(df)):
        ha_open.append((ha_open[i - 1] + ha_close.iloc[i - 1]) / 2.0)
    ha_open = pd.Series(ha_open, index=df.index)

    ha_high = pd.concat([df["high"], ha_open, ha_close], axis=1).max(axis=1)
    ha_low = pd.concat([df["low"], ha_open, ha_close], axis=1).min(axis=1)

    df["ha_open"] = ha_open
    df["ha_high"] = ha_high
    df["ha_low"] = ha_low
    df["ha_close"] = ha_close

    ha_range = (df["ha_high"] - df["ha_low"]).replace(0, np.nan)
    df["ha_body_pct"] = (df["ha_close"] - df["ha_open"]).abs() / ha_range
    df["ha_body_pct"] = df["ha_body_pct"].fillna(0)
    df["ha_color"] = np.where(df["ha_close"] >= df["ha_open"], "green", "red")

    return df


def is_ha_doji_like(row, max_body_pct=config.HA_MAX_BODY_PCT):
    """True if the HA candle qualifies as a small-bodied signal candle (doji/hammer/shooting star)."""
    return row["ha_body_pct"] < max_body_pct
