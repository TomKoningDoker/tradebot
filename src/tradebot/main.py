from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from tradebot import __version__
from tradebot.api import (
    routes_account,
    routes_bot,
    routes_dual_ema,
    routes_market,
    routes_orders,
    routes_positions,
    routes_strategies,
    ws,
)
from tradebot.api.deps import AppContainer
from tradebot.api.ws import UpdateHub
from tradebot.broker.client import AlpacaBrokerClient
from tradebot.broker.exceptions import BrokerError, RiskRejectedError
from tradebot.broker.sandbox import SandboxBrokerClient
from tradebot.broker.stream import AlpacaTradeStream
from tradebot.config import Settings, get_settings
from tradebot.engine.base import BotEngine
from tradebot.engine.dual_ema_runner import DualEmaRunner
from tradebot.engine.rule_runner import MultiRuleEmaStrategy
from tradebot.risk.guard import RiskGuard
from tradebot.storage.db import Store
from tradebot.storage.dual_ema_store import DualEmaStore

UI_DIR = Path(__file__).parent / "ui"


def create_app(
    *,
    settings: Settings | None = None,
    broker: AlpacaBrokerClient | None = None,
    store: Store | None = None,
    enable_stream: bool = True,
    sandbox_mode: bool | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    is_sandbox = cfg.demo_mode if sandbox_mode is None else sandbox_mode
    if broker is not None:
        broker_client = broker
        is_sandbox = isinstance(broker, SandboxBrokerClient)
    elif is_sandbox:
        broker_client = SandboxBrokerClient(cfg)
    else:
        broker_client = AlpacaBrokerClient(cfg)

    db_store = store or Store(cfg.db_path)
    dual_store = DualEmaStore(":memory:" if store is not None else cfg.db_path)
    risk_guard = RiskGuard(cfg)
    engine = BotEngine(broker=broker_client, risk=risk_guard)
    hub = UpdateHub()
    rule_runner = MultiRuleEmaStrategy(store=db_store, hub=hub)
    dual_runner = DualEmaRunner(engine=engine, dual_store=dual_store, log_store=db_store, hub=hub)
    engine.register_strategy(rule_runner)

    async def _on_trade_update(msg: dict[str, Any]) -> None:
        await engine.handle_trade_update(msg)
        await hub.broadcast("trade_update", msg.get("data", msg))

    stream = AlpacaTradeStream(cfg, on_update=_on_trade_update)
    container = AppContainer(
        settings=cfg,
        broker=broker_client,
        risk=risk_guard,
        engine=engine,
        hub=hub,
        stream=stream,
        store=db_store,
        rule_runner=rule_runner,
        dual_ema_store=dual_store,
        dual_ema_runner=dual_runner,
        sandbox_mode=is_sandbox,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if enable_stream and not is_sandbox:
            container.stream.start()
        container.dual_ema_runner.ensure_running_if_needed()
        try:
            yield
        finally:
            await container.dual_ema_runner.stop()
            await container.engine.stop()
            await container.stream.stop()
            await container.broker.aclose()
            container.dual_ema_store.close()
            if store is None:
                container.store.close()

    app = FastAPI(
        title="TradeBot API",
        version=__version__,
        description="Alpaca brokerage trading bot backend (Stocks & Crypto).",
        lifespan=lifespan,
    )
    app.state.container = container

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(BrokerError)
    async def _broker_error_handler(_: Request, exc: BrokerError) -> JSONResponse:
        content: dict[str, Any] = {"detail": exc.message}
        if exc.code is not None:
            content["broker_code"] = exc.code
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(RiskRejectedError)
    async def _risk_error_handler(_: Request, exc: RiskRejectedError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": exc.reason})

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "paper_mode": broker_client.is_paper,
            "sandbox_mode": is_sandbox,
            "broker_configured": broker_client.is_configured,
            "stream_connected": stream.connected,
        }

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(routes_account.router)
    api_v1.include_router(routes_positions.router)
    api_v1.include_router(routes_orders.router)
    api_v1.include_router(routes_market.router)
    api_v1.include_router(routes_bot.router)
    api_v1.include_router(routes_strategies.router)
    api_v1.include_router(routes_dual_ema.router)
    api_v1.include_router(ws.router)
    app.include_router(api_v1)

    if UI_DIR.exists():
        app.mount("/static", StaticFiles(directory=UI_DIR), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_ui() -> FileResponse:
            return FileResponse(UI_DIR / "index.html")

    return app


app = create_app()
