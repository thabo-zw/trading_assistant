"""
Deriv New API - Candle Feed
----------------------------
Connects to Deriv's NEW public market-data websocket and subscribes to
OHLC candles for one or more symbols on a single connection.

This replaces the polling workaround from live_monitor.py's previous
version. Adapted from a proven pattern (confirmed via real overnight run
logs on a separate pilot project — successful multi-symbol subscription,
real alerts delivered, clean reconnect after a dropped connection).

Key mechanism: Deriv's 'ohlc' stream pushes an update every time the
CURRENTLY FORMING candle changes (its open_time stays the same while it's
still forming). We track each symbol's last-seen open_time; the moment a
NEW open_time appears for a symbol, that means the previous open_time's
candle just closed, so we dispatch our last cached copy of it (which holds
its final OHLC values) before starting to cache the new one.
"""

import asyncio
import json
import logging

import websockets

logger = logging.getLogger("deriv_feed")


class DerivCandleFeed:
    """
    Manages a single websocket connection, subscribes to candle streams for
    one or more symbols, and invokes a callback every time a NEW CLOSED
    candle arrives for a given symbol (not on every mid-candle tick update).
    """

    def __init__(self, ws_url, on_new_candle):
        """
        ws_url: Deriv WebSocket URL (config.DERIV_WS_URL)
        on_new_candle: async callback(symbol: str, candle: dict) — candle
                       dict has keys: epoch, open, high, low, close
        """
        self.ws_url = ws_url
        self.on_new_candle = on_new_candle
        self._ws = None
        self._last_seen_epoch = {}      # symbol -> last candle epoch dispatched
        self._current_candle_raw = {}   # symbol -> latest raw candle dict (still forming)

    async def connect(self):
        self._ws = await websockets.connect(self.ws_url, ping_interval=20, ping_timeout=10)
        logger.info(f"Connected to Deriv new API public websocket: {self.ws_url}")

    async def subscribe_candles(self, symbol, granularity):
        """Subscribe to a rolling candle stream for one symbol."""
        request = {
            "ticks_history": symbol,
            "adjust_start_time": 1,
            "count": 2,          # only need the last 2 closed candles as a baseline
            "end": "latest",
            "style": "candles",
            "granularity": granularity,
            "subscribe": 1,
        }
        await self._ws.send(json.dumps(request))
        logger.info(f"Subscribed to {symbol} candles @ {granularity}s granularity")

    async def listen(self):
        """Main receive loop. Dispatches new CLOSED candles to the callback."""
        async for message in self._ws:
            data = json.loads(message)

            if data.get("error"):
                logger.error(f"Deriv API error: {data['error']}")
                continue

            symbol = data.get("echo_req", {}).get("ticks_history")
            if not symbol:
                continue

            # Initial response: 'candles' (list). Subsequent live updates: 'ohlc' (single dict).
            if "candles" in data:
                candles_raw = data["candles"]
                if len(candles_raw) >= 2:
                    # second-to-last is the most recent fully closed candle
                    await self._maybe_dispatch(symbol, candles_raw[-2])
                if candles_raw:
                    # seed the "currently forming" cache with the last candle in
                    # the snapshot, so we have a baseline to diff against once
                    # live 'ohlc' ticks start arriving for it
                    self._current_candle_raw[symbol] = dict(candles_raw[-1])
            elif "ohlc" in data:
                await self._handle_ohlc_tick(symbol, data["ohlc"])

    async def _handle_ohlc_tick(self, symbol, raw_ohlc):
        open_time = int(raw_ohlc.get("open_time", raw_ohlc.get("epoch", 0)))
        cached = self._current_candle_raw.get(symbol)
        cached_open_time = int(cached.get("open_time", cached.get("epoch", 0))) if cached else None

        if cached_open_time is not None and open_time > cached_open_time:
            # the cached candle just closed — dispatch it using its last known values
            await self._maybe_dispatch(symbol, cached)

        self._current_candle_raw[symbol] = dict(raw_ohlc)

    async def _maybe_dispatch(self, symbol, raw_candle):
        epoch_value = raw_candle.get("open_time", raw_candle.get("epoch"))
        candle = {
            "epoch": int(epoch_value),
            "open": float(raw_candle["open"]),
            "high": float(raw_candle["high"]),
            "low": float(raw_candle["low"]),
            "close": float(raw_candle["close"]),
        }
        last_epoch = self._last_seen_epoch.get(symbol)
        if last_epoch is None or candle["epoch"] > last_epoch:
            self._last_seen_epoch[symbol] = candle["epoch"]
            await self.on_new_candle(symbol, candle)

    async def close(self):
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass  # already closed/broken — fine, we're tearing down anyway
