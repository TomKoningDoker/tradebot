from __future__ import annotations

import json

import httpx
import pytest

from tradebot.broker.client import AlpacaBrokerClient
from tradebot.broker.exceptions import (
    BrokerAuthError,
    BrokerNotConfiguredError,
    BrokerNotFoundError,
)
from tradebot.broker.models import AssetClass, OrderRequest, OrderSide, TimeInForce
from tradebot.config import Settings


def _make_settings(configured: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        alpaca_api_key="PKTEST123" if configured else "",
        alpaca_secret_key="SKTEST456" if configured else "",
        alpaca_paper=True,
    )


async def test_broker_unconfigured_raises_503() -> None:
    broker = AlpacaBrokerClient(_make_settings(configured=False))
    try:
        with pytest.raises(BrokerNotConfiguredError) as exc_info:
            await broker.get_account()
        assert exc_info.value.status_code == 503
    finally:
        await broker.aclose()


async def test_broker_trading_and_market_data_requests() -> None:
    seen: list[tuple[str, str, dict[str, str]]] = []

    def trading_handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), dict(request.headers)))
        if request.url.path == "/v2/account":
            return httpx.Response(
                200,
                json={
                    "id": "acc-1",
                    "account_number": "PA12345",
                    "status": "ACTIVE",
                    "currency": "USD",
                    "cash": "100000.00",
                    "buying_power": "200000.00",
                    "equity": "100000.00",
                    "portfolio_value": "100000.00",
                },
            )
        if request.url.path == "/v2/positions/BTCUSD":
            return httpx.Response(
                200,
                json={
                    "asset_id": "crypto-btc",
                    "symbol": "BTCUSD",
                    "asset_class": "crypto",
                    "qty": "0.5",
                    "avg_entry_price": "90000",
                    "market_value": "47500",
                    "cost_basis": "45000",
                    "unrealized_pl": "2500",
                    "unrealized_plpc": "0.0555",
                    "current_price": "95000",
                },
            )
        if request.url.path == "/v2/orders" and request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "id": "ord-1",
                    "symbol": body["symbol"],
                    "qty": body.get("qty"),
                    "notional": body.get("notional"),
                    "type": body["type"],
                    "side": body["side"],
                    "time_in_force": body["time_in_force"],
                    "status": "accepted",
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    def data_handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), dict(request.headers)))
        if request.url.path == "/v2/stocks/quotes/latest":
            return httpx.Response(
                200,
                json={
                    "quotes": {
                        "AAPL": {
                            "t": "2026-12-29T12:00:00Z",
                            "bp": 230.1,
                            "bs": 100,
                            "ap": 230.2,
                            "as": 50,
                        }
                    }
                },
            )
        if request.url.path == "/v1beta3/crypto/us/latest/quotes":
            return httpx.Response(
                200,
                json={
                    "quotes": {
                        "BTC/USD": {
                            "t": "2026-12-29T12:00:00Z",
                            "bp": 95000.0,
                            "bs": 1.2,
                            "ap": 95010.0,
                            "as": 0.8,
                        }
                    }
                },
            )
        if request.url.path == "/v1beta3/crypto/us/bars":
            return httpx.Response(
                200,
                json={
                    "bars": {
                        "BTC/USD": [
                            {
                                "t": "2026-12-28T00:00:00Z",
                                "o": 94000,
                                "h": 96000,
                                "l": 93500,
                                "c": 95000,
                                "v": 120.5,
                                "n": 400,
                                "vw": 94800,
                            }
                        ]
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
    broker = AlpacaBrokerClient(_make_settings(), trading_http=trading_http, data_http=data_http)

    try:
        account = await broker.get_account()
        assert account.cash == 100000.0
        assert account.paper is True

        # Crypto position normalizes BTC/USD -> BTCUSD
        pos = await broker.get_position("BTC/USD")
        assert pos.symbol == "BTCUSD"
        assert pos.qty == 0.5

        # Submit order sends Alpaca auth headers
        order = await broker.submit_order(
            OrderRequest(symbol="BTC/USD", side=OrderSide.BUY, notional=100.0, time_in_force=TimeInForce.GTC)
        )
        assert order.id == "ord-1"
        assert order.status == "accepted"

        # Stock & crypto quotes
        stock_quote = await broker.get_latest_quote("AAPL")
        assert stock_quote.asset_class == AssetClass.STOCK
        assert stock_quote.ask_price == 230.2

        crypto_quote = await broker.get_latest_quote("BTC/USD")
        assert crypto_quote.asset_class == AssetClass.CRYPTO
        assert crypto_quote.bid_price == 95000.0

        # Crypto bars
        bars = await broker.get_bars("BTC/USD", timeframe="1Day", limit=5)
        assert len(bars.bars) == 1
        assert bars.bars[0].close == 95000.0

        # Verify auth header was sent
        assert seen[0][2]["apca-api-key-id"] == "PKTEST123"
    finally:
        await trading_http.aclose()
        await data_http.aclose()


async def test_broker_error_mapping() -> None:
    def err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/account":
            return httpx.Response(401, json={"message": "forbidden"})
        return httpx.Response(404, json={"message": "order not found"})

    http = httpx.AsyncClient(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(err_handler),
    )
    broker = AlpacaBrokerClient(_make_settings(), trading_http=http, data_http=http)
    try:
        with pytest.raises(BrokerAuthError):
            await broker.get_account()
        with pytest.raises(BrokerNotFoundError):
            await broker.get_order("missing")
    finally:
        await http.aclose()
