"""
Sends alert messages to Telegram via the Bot API.
"""

import requests
import config


def send_telegram_message(text):
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        print("[telegram_alert] Bot token / chat ID not set — skipping send. Message was:")
        print(text)
        return

    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": config.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown",
    }
    try:
        response = requests.post(url, data=payload, timeout=10)
        response.raise_for_status()
    except requests.RequestException as e:
        print(f"[telegram_alert] Failed to send message: {e}")


def format_signal_alert(direction, symbol, timeframe, zone_high, zone_low,
                         entry_price, stop_loss, target, timestamp,
                         trend_bias_4h=None, aligned_with_4h=None, ob_mitigated=None):
    arrow = "🔻" if direction == "bearish" else "🔺"
    bias_line = ""
    if trend_bias_4h is not None:
        align_note = "✅ aligned" if aligned_with_4h else "⚠️ against 4H bias"
        bias_line = f"4H Bias: {trend_bias_4h} ({align_note})\n"
    mitigation_line = ""
    if ob_mitigated is not None:
        mitigation_note = "zone since broken (informational)" if ob_mitigated else "zone still fresh/unbroken"
        mitigation_line = f"OB status: {mitigation_note}\n"
    return (
        f"{arrow} *{direction.upper()} Setup Detected*\n"
        f"Symbol: `{symbol}`\n"
        f"Timeframe: {timeframe}\n"
        f"{bias_line}"
        f"{mitigation_line}"
        f"Zone: {zone_low:.4f} - {zone_high:.4f}\n"
        f"Suggested Entry: {entry_price:.4f}\n"
        f"Stop Loss: {stop_loss:.4f}\n"
        f"Target (1:2 RR): {target:.4f}\n"
        f"Time: {timestamp}\n\n"
        f"_Confirm manually before entering._"
    )


def format_cross_alert(direction, symbol, timeframe, price, timestamp, candles_since_session_start=None):
    """
    Lightweight alert for the simplified strategy: just the EMA/VWAP-Band-1
    crossover trigger — no auto-detected zone, entry, SL, or target. You do
    the market structure / order block / entry analysis manually from here.
    """
    arrow = "🔻" if direction == "bearish" else "🔺"
    session_line = ""
    if candles_since_session_start is not None:
        note = " (⚠️ just after session reset — VWAP may be noisy)" if candles_since_session_start < 8 else ""
        session_line = f"Candles since session start: {candles_since_session_start}{note}\n"
    return (
        f"{arrow} *{direction.upper()} EMA/VWAP Cross*\n"
        f"Symbol: `{symbol}`\n"
        f"Timeframe: {timeframe}\n"
        f"{session_line}"
        f"Price at cross: {price:.4f}\n"
        f"Time: {timestamp}\n\n"
        f"_Go analyze structure/OBs/entry manually from here._"
    )


def format_convergence_alert(direction, symbol, timeframe, price, timestamp, gap, avg_range):
    """
    Early-warning alert: EMA is converging toward a VWAP band, cross hasn't
    confirmed yet. Gives you leeway to start analysis before the actual cross.
    """
    arrow = "🔻" if direction == "bearish" else "🔺"
    gap_pct_of_range = (gap / avg_range * 100) if avg_range else 0
    return (
        f"👀 *{direction.upper()} Convergence Warning*\n"
        f"Symbol: `{symbol}`\n"
        f"Timeframe: {timeframe}\n"
        f"EMA closing in on VWAP band — gap: {gap:.4f} ({gap_pct_of_range:.0f}% of avg range)\n"
        f"Price: {price:.4f}\n"
        f"Time: {timestamp}\n\n"
        f"_Not confirmed yet — cross hasn't happened. Early heads-up only._"
    )
