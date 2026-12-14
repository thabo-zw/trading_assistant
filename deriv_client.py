"""
Deriv WebSocket API client.
Handles fetching historical candles and subscribing to live candle updates.

Deriv API docs: https://api.deriv.com/
"""

import json
import asyncio
import websockets
import pandas as pd

import config


class DerivClient:
    """
    Used for ONE-SHOT historical candle pulls (backtest.py, price_break_analysis.py).
    For live streaming, use deriv_feed.DerivCandleFeed instead — this class's
    subscribe_candles is kept only for backward compatibility, not used by
    the current live_monitor.py.
    """
    def __init__(self, app_id=None, api_token=None):
        self.app_id = app_id or config.DERIV_APP_ID
        self.api_token = api_token or config.DERIV_API_TOKEN
        self.ws_url = config.DERIV_WS_URL  # new public endpoint needs no app_id query param
        self.ws = None

    async def connect(self):
        self.ws = await websockets.connect(self.ws_url)
        if self.api_token:
            await self._authorize()

    async def _authorize(self):
        await self.ws.send(json.dumps({"authorize": self.api_token}))
        response = json.loads(await self.ws.recv())
        if "error" in response:
            raise RuntimeError(f"Deriv auth failed: {response['error']['message']}")

    async def close(self):
        if self.ws:
            await self.ws.close()

    async def get_historical_candles(self, symbol, granularity, count=1000):
        """
        Fetch historical OHLC candles.
        granularity: seconds per candle (300=5m, 900=15m, 3600=1h, 14400=4h)
        Returns a pandas DataFrame with columns: epoch, open, high, low, close, datetime

        NOTE: the new public endpoint appears to cap a single request at
        ~1000 candles regardless of the `count` requested. For larger
        pulls, use get_historical_candles_paginated instead.
        """
        request = {
            "ticks_history": symbol,
            "adjust_start_time": 1,
            "count": count,
            "end": "latest",
            "start": 1,
            "style": "candles",
            "granularity": granularity,
        }
        await self.ws.send(json.dumps(request))
        response = json.loads(await self.ws.recv())

        if "error" in response:
            raise RuntimeError(f"Deriv API error: {response['error']['message']}")

        candles = response.get("candles", [])
        df = pd.DataFrame(candles)
        df = df.rename(columns={"epoch": "epoch"})
        df["datetime"] = pd.to_datetime(df["epoch"], unit="s")
        for col in ["open", "high", "low", "close"]:
            df[col] = df[col].astype(float)
        return df[["epoch", "datetime", "open", "high", "low", "close"]]

    async def get_historical_candles_paginated(self, symbol, granularity, total_count, page_size=1000):
        """
        Fetches more candles than a single request allows by walking
        backward in time across multiple requests, using each page's
        earliest candle epoch as the `end` boundary for the next page.

        Returns a single DataFrame, sorted chronologically ascending, with
        duplicates removed (page boundaries can overlap by one candle).
        """
        all_pages = []
        end_epoch = "latest"
        remaining = total_count

        while remaining > 0:
            this_page_size = min(page_size, remaining)
            request = {
                "ticks_history": symbol,
                "adjust_start_time": 1,
                "count": this_page_size,
                "end": end_epoch,
                "start": 1,
                "style": "candles",
                "granularity": granularity,
            }
            await self.ws.send(json.dumps(request))
            response = json.loads(await self.ws.recv())

            if "error" in response:
                raise RuntimeError(f"Deriv API error: {response['error']['message']}")

            candles = response.get("candles", [])
            if not candles:
                break  # no more history available

            page_df = pd.DataFrame(candles)
            page_df["datetime"] = pd.to_datetime(page_df["epoch"], unit="s")
            for col in ["open", "high", "low", "close"]:
                page_df[col] = page_df[col].astype(float)
            all_pages.append(page_df[["epoch", "datetime", "open", "high", "low", "close"]])

            oldest_epoch_this_page = int(page_df["epoch"].min())
            if len(candles) < this_page_size:
                break  # server returned fewer than asked — reached the start of available history
            end_epoch = oldest_epoch_this_page - 1  # next page ends just before this page started
            remaining -= len(candles)

        if not all_pages:
            return pd.DataFrame(columns=["epoch", "datetime", "open", "high", "low", "close"])

        full_df = pd.concat(all_pages, ignore_index=True)
        full_df = full_df.drop_duplicates(subset="epoch").sort_values("epoch").reset_index(drop=True)
        return full_df

    async def subscribe_candles(self, symbol, granularity, callback):
        """
        Subscribes to live candle updates. Calls `callback(candle_dict)` on every update.
        Runs indefinitely — intended to be run inside an asyncio task.
        """
        request = {
            "ticks_history": symbol,
            "adjust_start_time": 1,
            "count": 1,
            "end": "latest",
            "start": 1,
            "style": "candles",
            "granularity": granularity,
            "subscribe": 1,
        }
        await self.ws.send(json.dumps(request))

        async for message in self.ws:
            data = json.loads(message)
            if "error" in data:
                raise RuntimeError(f"Deriv subscription error: {data['error']['message']}")
            if data.get("msg_type") == "ohlc":
                ohlc = data["ohlc"]
                candle = {
                    "epoch": int(ohlc["epoch"]),
                    "open": float(ohlc["open"]),
                    "high": float(ohlc["high"]),
                    "low": float(ohlc["low"]),
                    "close": float(ohlc["close"]),
                }
                await callback(candle)


async def _demo():
    """Quick sanity check — fetch last 20 15M candles and print them."""
    client = DerivClient()
    await client.connect()
    df = await client.get_historical_candles(config.SYMBOL, config.TF_15M, count=20)
    print(df)
    await client.close()


if __name__ == "__main__":
    asyncio.run(_demo())
