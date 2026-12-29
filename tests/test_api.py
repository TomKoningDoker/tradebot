from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from tradebot.broker.client import AlpacaBrokerClient
from tradebot.config import Settings
from tradebot.engine.base import BotEngine, Strategy
from tradebot.main import create_app
from tradebot.storage.db import Store


class DummyStrategy(Strategy):
    name = "dummy"
    symbols = ("AAPL",)
    interval_seconds = 0.05

    def __init__(self) -> None:
        self.ticks = 0

    async def on_tick(self, engine: BotEngine) -> None:
        self.ticks += 1


def _build_test_app(configured: bool = True):
    settings = Settings(
        _env_file=None,
        alpaca_api_key="PKTEST" if configured else "",
        alpaca_secret_key="SKTEST" if configured else "",
        alpaca_paper=True,
        risk_max_order_notional=1000.0,
        risk_max_order_qty=50.0,
    )

    def trading_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/account":
            return httpx.Response(
                200,
                json={
                    "id": "acc-1",
                    "status": "ACTIVE",
                    "cash": "50000",
                    "buying_power": "100000",
                    "equity": "50000",
                    "portfolio_value": "50000",
                },
            )
        if request.url.path == "/v2/clock":
            return httpx.Response(
                200,
                json={
                    "timestamp": "2026-12-29T15:00:00Z",
                    "is_open": True,
                    "next_open": "2026-12-30T14:30:00Z",
                    "next_close": "2026-12-29T21:00:00Z",
                },
            )
        if request.url.path == "/v2/positions":
            return httpx.Response(200, json=[])
        if request.url.path == "/v2/orders" and request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "id": "ord-99",
                    "symbol": body["symbol"],
                    "qty": body.get("qty"),
                    "notional": body.get("notional"),
                    "type": body["type"],
                    "side": body["side"],
                    "time_in_force": body["time_in_force"],
                    "status": "new",
                },
            )
        if request.url.path == "/v2/orders" and request.method == "DELETE":
            return httpx.Response(200, json=[{"id": "ord-99", "status": 200}])
        return httpx.Response(404, json={"message": "not found"})

    def data_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1beta3/crypto/us/latest/quotes":
            return httpx.Response(
                200,
                json={
                    "quotes": {
                        "BTC/USD": {
                            "t": "2026-12-29T15:00:00Z",
                            "bp": 95000.0,
                            "bs": 0.5,
                            "ap": 95005.0,
                            "as": 0.4,
                        }
                    }
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    trading_http = httpx.AsyncClient(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(trading_handler),
    )
    data_http = httpx.AsyncClient(
        base_url="https://data.alpaca.markets",
        transport=httpx.MockTransport(data_handler),
    )
    broker = AlpacaBrokerClient(settings, trading_http=trading_http, data_http=data_http)
    store = Store(":memory:", seed_defaults=False)
    return create_app(settings=settings, broker=broker, store=store, enable_stream=False)


def test_health_and_account_and_market_routes() -> None:
    app = _build_test_app()
    with TestClient(app) as client:
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["paper_mode"] is True

        acc = client.get("/api/v1/account")
        assert acc.status_code == 200
        assert acc.json()["cash"] == 50000.0

        clk = client.get("/api/v1/clock")
        assert clk.status_code == 200
        assert clk.json()["is_open"] is True

        quote = client.get("/api/v1/market/quote/BTC/USD")
        assert quote.status_code == 200
        assert quote.json()["symbol"] == "BTC/USD"
        assert quote.json()["asset_class"] == "crypto"


def test_order_submission_and_kill_switch() -> None:
    app = _build_test_app()
    with TestClient(app) as client:
        # Allowed order succeeds
        res = client.post(
            "/api/v1/orders",
            json={"symbol": "AAPL", "side": "buy", "qty": 2, "time_in_force": "day"},
        )
        assert res.status_code == 201
        assert res.json()["id"] == "ord-99"

        # Risk limit rejection returns 403
        bad = client.post(
            "/api/v1/orders",
            json={"symbol": "AAPL", "side": "buy", "qty": 500, "time_in_force": "day"},
        )
        assert bad.status_code == 403

        # Activate kill switch and cancel open orders
        ks = client.post(
            "/api/v1/risk/kill-switch",
            json={"active": True, "reason": "emergency", "cancel_open_orders": True},
        )
        assert ks.status_code == 200
        assert ks.json()["risk"]["kill_switch_active"] is True
        assert ks.json()["cancelled_orders_count"] == 1

        # Subsequent order is blocked
        blocked = client.post(
            "/api/v1/orders",
            json={"symbol": "AAPL", "side": "buy", "qty": 1, "time_in_force": "day"},
        )
        assert blocked.status_code == 403


def test_bot_lifecycle_and_websocket() -> None:
    app = _build_test_app()
    strat = DummyStrategy()
    app.state.container.engine.register_strategy(strat)

    with TestClient(app) as client, client.websocket_connect("/api/v1/ws/updates") as ws:
        initial = ws.receive_json()
        assert initial["type"] == "status"
        assert initial["data"]["state"] == "stopped"

        ws.send_text("ping")
        assert ws.receive_json() == {"type": "pong"}

        start = client.post("/api/v1/bot/start", json={"strategy": "dummy"})
        assert start.status_code == 200
        assert start.json()["state"] == "running"

        update = ws.receive_json()
        assert update["type"] == "bot_status"
        assert update["data"]["state"] == "running"

        stop = client.post("/api/v1/bot/stop")
        assert stop.status_code == 200
        assert stop.json()["state"] == "stopped"


def test_unconfigured_account_returns_503() -> None:
    app = _build_test_app(configured=False)
    with TestClient(app) as client:
        res = client.get("/api/v1/account")
        assert res.status_code == 503
        assert "not configured" in res.json()["detail"]
