from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from tradebot.broker.client import AlpacaBrokerClient
from tradebot.broker.models import OrderInfo, OrderRequest
from tradebot.risk.guard import RiskGuard

logger = logging.getLogger(__name__)


class BotState(StrEnum):
    STOPPED = "stopped"
    RUNNING = "running"


class BotStatus(BaseModel):
    state: BotState
    paper_mode: bool
    broker_configured: bool
    stream_connected: bool
    active_strategy: str | None = None
    available_strategies: list[str]
    started_at: datetime | None = None
    last_error: str | None = None


class Strategy(ABC):
    """Base interface for trading strategies plugged into BotEngine."""

    name: str
    symbols: tuple[str, ...] = ()
    interval_seconds: float = 60.0

    async def on_start(self, engine: BotEngine) -> None:
        return None

    async def on_stop(self, engine: BotEngine) -> None:
        return None

    @abstractmethod
    async def on_tick(self, engine: BotEngine) -> None:
        """Called periodically while the bot is running."""

    async def on_trade_update(self, engine: BotEngine, event: dict[str, Any]) -> None:
        return None


class BotEngine:
    """Manages strategy lifecycle and guarded order submission."""

    def __init__(self, broker: AlpacaBrokerClient, risk: RiskGuard) -> None:
        self.broker = broker
        self.risk = risk
        self._strategies: dict[str, Strategy] = {}
        self._active_strategy: Strategy | None = None
        self._state = BotState.STOPPED
        self._started_at: datetime | None = None
        self._last_error: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def register_strategy(self, strategy: Strategy) -> None:
        self._strategies[strategy.name] = strategy

    def list_strategies(self) -> list[str]:
        return sorted(self._strategies.keys())

    async def submit_guarded_order(
        self,
        order: OrderRequest,
        *,
        reference_price: float | None = None,
    ) -> OrderInfo:
        self.risk.validate_order(order, reference_price=reference_price)
        return await self.broker.submit_order(order)

    async def start(self, strategy_name: str | None = None) -> None:
        if self._state == BotState.RUNNING:
            return
        if strategy_name is not None:
            strategy = self._strategies.get(strategy_name)
            if strategy is None:
                raise KeyError(f"Unknown strategy '{strategy_name}'.")
            self._active_strategy = strategy
        elif self._active_strategy is None and self._strategies:
            self._active_strategy = next(iter(self._strategies.values()))

        self._stop_event.clear()
        self._state = BotState.RUNNING
        self._started_at = datetime.now(UTC)
        self._last_error = None

        if self._active_strategy is not None:
            self._task = asyncio.create_task(
                self._run_strategy_loop(self._active_strategy),
                name=f"strategy-{self._active_strategy.name}",
            )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._state = BotState.STOPPED
        self._started_at = None

    async def handle_trade_update(self, event: dict[str, Any]) -> None:
        if self._state == BotState.RUNNING and self._active_strategy is not None:
            try:
                await self._active_strategy.on_trade_update(self, event)
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("Strategy on_trade_update error")

    def status(self, *, stream_connected: bool = False) -> BotStatus:
        return BotStatus(
            state=self._state,
            paper_mode=self.broker.is_paper,
            broker_configured=self.broker.is_configured,
            stream_connected=stream_connected,
            active_strategy=self._active_strategy.name if self._active_strategy else None,
            available_strategies=self.list_strategies(),
            started_at=self._started_at,
            last_error=self._last_error,
        )

    async def _run_strategy_loop(self, strategy: Strategy) -> None:
        try:
            await strategy.on_start(self)
            while not self._stop_event.is_set():
                try:
                    await strategy.on_tick(self)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._last_error = str(exc)
                    logger.exception("Strategy '%s' tick error", strategy.name)
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=max(strategy.interval_seconds, 0.1),
                    )
                except TimeoutError:
                    pass
        finally:
            try:
                await strategy.on_stop(self)
            except Exception:
                logger.exception("Strategy '%s' stop error", strategy.name)
