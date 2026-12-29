from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import websockets

from tradebot.config import Settings

logger = logging.getLogger(__name__)

STREAM_PAPER_URL = "wss://paper-api.alpaca.markets/stream"
STREAM_LIVE_URL = "wss://api.alpaca.markets/stream"

UpdateCallback = Callable[[dict[str, Any]], Awaitable[None]]


class AlpacaTradeStream:
    """Maintains an Alpaca trade_updates WebSocket connection with backoff."""

    def __init__(self, settings: Settings, on_update: UpdateCallback) -> None:
        self._settings = settings
        self._on_update = on_update
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.connected: bool = False

    @property
    def stream_url(self) -> str:
        return STREAM_PAPER_URL if self._settings.alpaca_paper else STREAM_LIVE_URL

    def start(self) -> None:
        if not self._settings.has_alpaca_credentials:
            logger.info("Alpaca credentials not set; trade_updates stream idle.")
            return
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="alpaca-trade-stream")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self.connected = False

    async def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                await self._connect_and_listen()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                logger.warning("Alpaca trade stream error: %s (retrying in %.1fs)", exc, backoff)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)

    async def _connect_and_listen(self) -> None:
        async with websockets.connect(self.stream_url, ping_interval=20, ping_timeout=20) as ws:
            auth_payload = {
                "action": "authenticate",
                "data": {
                    "key_id": self._settings.alpaca_api_key.get_secret_value(),
                    "secret_key": self._settings.alpaca_secret_key.get_secret_value(),
                },
            }
            await ws.send(json.dumps(auth_payload))
            auth_raw = await ws.recv()
            auth_msg = json.loads(auth_raw)
            if (auth_msg.get("data") or {}).get("status") != "authorized":
                raise RuntimeError(f"Alpaca stream auth failed: {auth_msg}")

            await ws.send(json.dumps({"action": "listen", "data": {"streams": ["trade_updates"]}}))
            self.connected = True
            logger.info("Connected to Alpaca trade_updates stream (%s).", self.stream_url)

            async for raw in ws:
                if self._stop_event.is_set():
                    break
                msg = json.loads(raw)
                if msg.get("stream") == "trade_updates":
                    await self._on_update(msg)
