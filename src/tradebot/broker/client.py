from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import httpx

from tradebot.broker.exceptions import (
    BrokerAuthError,
    BrokerError,
    BrokerNotConfiguredError,
    BrokerNotFoundError,
)
from tradebot.broker.models import (
    AccountInfo,
    AssetClass,
    AssetInfo,
    BarInfo,
    BarsResponse,
    MarketClock,
    OrderInfo,
    OrderRequest,
    OrderStatusFilter,
    PositionInfo,
    QuoteInfo,
)
from tradebot.config import Settings

TRADING_PAPER_URL = "https://paper-api.alpaca.markets"
TRADING_LIVE_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"

POPULAR_SYMBOLS: tuple[str, ...] = (
    "GLD",
    "IAU",
    "SLV",
    "SPY",
    "QQQ",
    "AAPL",
    "NVDA",
    "MSFT",
    "TSLA",
    "BTC/USD",
    "ETH/USD",
    "SOL/USD",
)
POPULAR_RANK = {sym: idx for idx, sym in enumerate(POPULAR_SYMBOLS)}
ASSETS_CACHE_TTL_S = 900.0


def detect_asset_class(symbol: str, asset_class: AssetClass | None = None) -> AssetClass:
    if asset_class is not None:
        return asset_class
    return AssetClass.CRYPTO if "/" in symbol else AssetClass.STOCK


def normalize_position_symbol(symbol: str) -> str:
    """Alpaca position endpoints expect crypto symbols without a slash (e.g. BTCUSD)."""
    return symbol.strip().upper().replace("/", "")


class AlpacaBrokerClient:
    """Async REST client for Alpaca Trading v2 and Market Data (Stocks + Crypto)."""

    def __init__(
        self,
        settings: Settings,
        trading_http: httpx.AsyncClient | None = None,
        data_http: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        trading_base = TRADING_PAPER_URL if settings.alpaca_paper else TRADING_LIVE_URL
        self._trading_http = trading_http or httpx.AsyncClient(
            base_url=trading_base,
            timeout=httpx.Timeout(15.0, connect=5.0),
        )
        self._data_http = data_http or httpx.AsyncClient(
            base_url=DATA_URL,
            timeout=httpx.Timeout(15.0, connect=5.0),
        )
        self._owns_clients = trading_http is None and data_http is None
        self._assets_cache: list[AssetInfo] = []
        self._assets_cached_at: float = 0.0

    @property
    def is_paper(self) -> bool:
        return self._settings.alpaca_paper

    @property
    def is_configured(self) -> bool:
        return self._settings.has_alpaca_credentials

    async def aclose(self) -> None:
        if self._owns_clients:
            await self._trading_http.aclose()
            await self._data_http.aclose()

    def _auth_headers(self, required: bool = True) -> dict[str, str]:
        if not self._settings.has_alpaca_credentials:
            if required:
                raise BrokerNotConfiguredError()
            return {}
        return {
            "APCA-API-KEY-ID": self._settings.alpaca_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self._settings.alpaca_secret_key.get_secret_value(),
        }

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth_required: bool = True,
    ) -> Any:
        headers = self._auth_headers(required=auth_required)
        try:
            response = await client.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise BrokerError(f"Alpaca network error: {exc}", status_code=502) from exc

        if response.status_code == 204:
            return None

        if response.is_success:
            return response.json() if response.content else None

        detail = response.text
        code: int | None = None
        try:
            err_data = response.json()
            if isinstance(err_data, dict):
                detail = str(err_data.get("message") or detail)
                raw_code = err_data.get("code")
                if isinstance(raw_code, int):
                    code = raw_code
        except ValueError:
            pass

        if response.status_code in (401, 403):
            raise BrokerAuthError(detail or "Alpaca authentication failed.")
        if response.status_code == 404:
            raise BrokerNotFoundError(detail or "Resource not found on Alpaca.")
        raise BrokerError(detail or "Alpaca request failed.", status_code=response.status_code, code=code)

    # --- Account & Clock ---

    async def get_account(self) -> AccountInfo:
        data = await self._request(self._trading_http, "GET", "/v2/account")
        return AccountInfo.model_validate({**data, "paper": self.is_paper})

    async def get_clock(self) -> MarketClock:
        data = await self._request(self._trading_http, "GET", "/v2/clock")
        return MarketClock.model_validate(data)

    # --- Positions ---

    async def list_positions(self) -> list[PositionInfo]:
        data = await self._request(self._trading_http, "GET", "/v2/positions")
        return [PositionInfo.model_validate(item) for item in data]

    async def get_position(self, symbol: str) -> PositionInfo:
        norm = normalize_position_symbol(symbol)
        data = await self._request(self._trading_http, "GET", f"/v2/positions/{norm}")
        return PositionInfo.model_validate(data)

    async def close_position(
        self,
        symbol: str,
        *,
        qty: float | None = None,
        percentage: float | None = None,
    ) -> OrderInfo:
        norm = normalize_position_symbol(symbol)
        params: dict[str, Any] = {}
        if qty is not None:
            params["qty"] = str(qty)
        if percentage is not None:
            params["percentage"] = str(percentage)
        data = await self._request(
            self._trading_http,
            "DELETE",
            f"/v2/positions/{norm}",
            params=params or None,
        )
        return OrderInfo.model_validate(data)

    async def close_all_positions(self, cancel_orders: bool = True) -> list[dict[str, Any]]:
        data = await self._request(
            self._trading_http,
            "DELETE",
            "/v2/positions",
            params={"cancel_orders": str(cancel_orders).lower()},
        )
        return data or []

    # --- Orders ---

    async def list_orders(
        self,
        *,
        status: OrderStatusFilter = OrderStatusFilter.OPEN,
        limit: int = 50,
        symbols: list[str] | None = None,
    ) -> list[OrderInfo]:
        params: dict[str, Any] = {"status": status.value, "limit": limit}
        if symbols:
            params["symbols"] = ",".join(s.strip().upper() for s in symbols)
        data = await self._request(self._trading_http, "GET", "/v2/orders", params=params)
        return [OrderInfo.model_validate(item) for item in data]

    async def get_order(self, order_id: str) -> OrderInfo:
        data = await self._request(self._trading_http, "GET", f"/v2/orders/{order_id}")
        return OrderInfo.model_validate(data)

    async def submit_order(self, order: OrderRequest) -> OrderInfo:
        data = await self._request(
            self._trading_http,
            "POST",
            "/v2/orders",
            json_body=order.to_alpaca_payload(),
        )
        return OrderInfo.model_validate(data)

    async def cancel_order(self, order_id: str) -> None:
        await self._request(self._trading_http, "DELETE", f"/v2/orders/{order_id}")

    async def cancel_all_orders(self) -> list[dict[str, Any]]:
        data = await self._request(self._trading_http, "DELETE", "/v2/orders")
        return data or []

    # --- Market Data (Stocks + Crypto) ---

    async def get_latest_quote(
        self,
        symbol: str,
        asset_class: AssetClass | None = None,
    ) -> QuoteInfo:
        sym = symbol.strip().upper()
        cls = detect_asset_class(sym, asset_class)
        if cls == AssetClass.CRYPTO:
            path = "/v1beta3/crypto/us/latest/quotes"
            params: dict[str, Any] = {"symbols": sym}
            auth_required = False
        else:
            path = "/v2/stocks/quotes/latest"
            params = {"symbols": sym, "feed": self._settings.alpaca_stock_feed}
            auth_required = True

        data = await self._request(
            self._data_http,
            "GET",
            path,
            params=params,
            auth_required=auth_required,
        )
        raw = (data.get("quotes") or {}).get(sym)
        if not raw:
            raise BrokerNotFoundError(f"No latest quote found for symbol '{sym}'.")

        return QuoteInfo(
            symbol=sym,
            asset_class=cls,
            timestamp=raw["t"],
            bid_price=float(raw.get("bp", 0.0)),
            bid_size=float(raw.get("bs", 0.0)),
            ask_price=float(raw.get("ap", 0.0)),
            ask_size=float(raw.get("as", 0.0)),
        )

    async def get_bars(
        self,
        symbol: str,
        *,
        timeframe: str = "1Day",
        limit: int = 100,
        start: datetime | None = None,
        end: datetime | None = None,
        sort: str | None = None,
        asset_class: AssetClass | None = None,
    ) -> BarsResponse:
        sym = symbol.strip().upper()
        cls = detect_asset_class(sym, asset_class)
        params: dict[str, Any] = {
            "symbols": sym,
            "timeframe": timeframe,
            "limit": limit,
        }
        if start is not None:
            params["start"] = start.isoformat()
        if end is not None:
            params["end"] = end.isoformat()
        if sort is not None:
            params["sort"] = sort

        if cls == AssetClass.CRYPTO:
            path = "/v1beta3/crypto/us/bars"
            auth_required = False
        else:
            path = "/v2/stocks/bars"
            params["feed"] = self._settings.alpaca_stock_feed
            auth_required = True

        data = await self._request(
            self._data_http,
            "GET",
            path,
            params=params,
            auth_required=auth_required,
        )
        raw_bars = (data.get("bars") or {}).get(sym, [])
        bars = [
            BarInfo(
                timestamp=b["t"],
                open=float(b["o"]),
                high=float(b["h"]),
                low=float(b["l"]),
                close=float(b["c"]),
                volume=float(b["v"]),
                trade_count=int(b["n"]) if b.get("n") is not None else None,
                vwap=float(b["vw"]) if b.get("vw") is not None else None,
            )
            for b in raw_bars
        ]
        return BarsResponse(symbol=sym, asset_class=cls, timeframe=timeframe, bars=bars)

    # --- Assets / Ticker Search ---

    async def _load_tradable_assets(self) -> list[AssetInfo]:
        now = time.monotonic()
        if self._assets_cache and (now - self._assets_cached_at) < ASSETS_CACHE_TTL_S:
            return self._assets_cache

        equities = await self._request(
            self._trading_http,
            "GET",
            "/v2/assets",
            params={"status": "active", "asset_class": "us_equity"},
        )
        crypto = await self._request(
            self._trading_http,
            "GET",
            "/v2/assets",
            params={"status": "active", "asset_class": "crypto"},
        )
        parsed: list[AssetInfo] = []
        for raw, cls in ((equities or [], AssetClass.STOCK), (crypto or [], AssetClass.CRYPTO)):
            for item in raw:
                if not item.get("tradable"):
                    continue
                parsed.append(
                    AssetInfo(
                        symbol=str(item.get("symbol", "")).upper(),
                        name=str(item.get("name") or ""),
                        asset_class=cls,
                        exchange=str(item.get("exchange") or ""),
                        tradable=True,
                        fractionable=bool(item.get("fractionable", False)),
                    )
                )
        self._assets_cache = parsed
        self._assets_cached_at = now
        return parsed

    async def search_assets(
        self,
        query: str = "",
        *,
        asset_class: AssetClass | None = None,
        limit: int = 20,
    ) -> list[AssetInfo]:
        assets = await self._load_tradable_assets()
        if asset_class is not None:
            assets = [a for a in assets if a.asset_class == asset_class]

        q = query.strip()
        if not q:
            popular = [a for a in assets if a.symbol in POPULAR_RANK]
            popular.sort(key=lambda a: POPULAR_RANK[a.symbol])
            if len(popular) >= limit:
                return popular[:limit]
            seen = {a.symbol for a in popular}
            rest = [a for a in assets if a.symbol not in seen][: limit - len(popular)]
            return popular + rest

        q_up = q.upper()
        q_low = q.lower()
        scored: list[tuple[int, int, str, AssetInfo]] = []
        for asset in assets:
            sym = asset.symbol
            name_low = asset.name.lower()
            pop = POPULAR_RANK.get(sym, 999)
            if sym == q_up:
                rank = 0
            elif sym.startswith(q_up):
                rank = 1
            elif f" {q_low} " in f" {name_low} " or name_low.startswith(f"{q_low} "):
                rank = 2
            elif q_up in sym:
                rank = 3
            elif q_low in name_low:
                rank = 4
            else:
                continue
            scored.append((rank, pop, sym, asset))

        scored.sort(key=lambda item: (item[0], item[1], len(item[2]), item[2]))
        return [item[3] for item in scored[:limit]]
