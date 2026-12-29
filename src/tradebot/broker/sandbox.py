from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from tradebot.broker.client import AlpacaBrokerClient, detect_asset_class, normalize_position_symbol
from tradebot.broker.exceptions import BrokerNotFoundError
from tradebot.broker.models import (
    AccountInfo,
    AssetClass,
    AssetInfo,
    BarsResponse,
    MarketClock,
    OrderInfo,
    OrderRequest,
    OrderSide,
    OrderStatusFilter,
    PositionInfo,
    QuoteInfo,
)

SANDBOX_ASSETS: tuple[AssetInfo, ...] = (
    AssetInfo(symbol="GLD", name="SPDR Gold Shares ETF", asset_class=AssetClass.STOCK, exchange="ARCA", fractionable=True),
    AssetInfo(symbol="IAU", name="iShares Gold Trust ETF", asset_class=AssetClass.STOCK, exchange="ARCA", fractionable=True),
    AssetInfo(symbol="GDX", name="VanEck Gold Miners ETF", asset_class=AssetClass.STOCK, exchange="ARCA", fractionable=True),
    AssetInfo(symbol="SLV", name="iShares Silver Trust ETF", asset_class=AssetClass.STOCK, exchange="ARCA", fractionable=True),
    AssetInfo(symbol="SPY", name="SPDR S&P 500 ETF Trust", asset_class=AssetClass.STOCK, exchange="ARCA", fractionable=True),
    AssetInfo(symbol="QQQ", name="Invesco QQQ Trust (Nasdaq-100)", asset_class=AssetClass.STOCK, exchange="NASDAQ", fractionable=True),
    AssetInfo(symbol="AAPL", name="Apple Inc.", asset_class=AssetClass.STOCK, exchange="NASDAQ", fractionable=True),
    AssetInfo(symbol="NVDA", name="NVIDIA Corporation", asset_class=AssetClass.STOCK, exchange="NASDAQ", fractionable=True),
    AssetInfo(symbol="MSFT", name="Microsoft Corporation", asset_class=AssetClass.STOCK, exchange="NASDAQ", fractionable=True),
    AssetInfo(symbol="TSLA", name="Tesla, Inc.", asset_class=AssetClass.STOCK, exchange="NASDAQ", fractionable=True),
    AssetInfo(symbol="AMZN", name="Amazon.com, Inc.", asset_class=AssetClass.STOCK, exchange="NASDAQ", fractionable=True),
    AssetInfo(symbol="BTC/USD", name="Bitcoin / US Dollar", asset_class=AssetClass.CRYPTO, exchange="CRYPTO", fractionable=True),
    AssetInfo(symbol="ETH/USD", name="Ethereum / US Dollar", asset_class=AssetClass.CRYPTO, exchange="CRYPTO", fractionable=True),
    AssetInfo(symbol="SOL/USD", name="Solana / US Dollar", asset_class=AssetClass.CRYPTO, exchange="CRYPTO", fractionable=True),
)
from tradebot.config import Settings
from tradebot.engine.simulator import generate_synthetic_bars


class SandboxBrokerClient(AlpacaBrokerClient):
    """In-memory simulated broker for 24/7 local testing without touching Alpaca."""

    def __init__(self, settings: Settings, *, starting_cash: float = 100_000.0) -> None:
        super().__init__(settings)
        self._cash = starting_cash
        self._starting_equity = starting_cash
        self._tick_step = 0
        self._positions: dict[str, dict[str, Any]] = {}
        self._orders: dict[str, OrderInfo] = {}

    @property
    def is_paper(self) -> bool:
        return True

    @property
    def is_configured(self) -> bool:
        return True

    @property
    def is_sandbox(self) -> bool:
        return True

    def advance_tick(self, steps: int = 1) -> int:
        self._tick_step += max(1, steps)
        return self._tick_step

    def _current_price(self, symbol: str) -> float:
        bars = generate_synthetic_bars(symbol, "30Min", count=40, seed_offset=self._tick_step)
        return bars[-1].close

    async def get_account(self) -> AccountInfo:
        positions = await self.list_positions()
        long_mv = sum(p.market_value for p in positions)
        equity = self._cash + long_mv
        return AccountInfo(
            id="sandbox-local",
            account_number="SANDBOX-TEST",
            status="ACTIVE",
            currency="USD",
            cash=round(self._cash, 2),
            buying_power=round(self._cash * 2.0, 2),
            equity=round(equity, 2),
            portfolio_value=round(equity, 2),
            last_equity=round(self._starting_equity, 2),
            long_market_value=round(long_mv, 2),
            short_market_value=0.0,
            paper=True,
        )

    async def get_clock(self) -> MarketClock:
        now = datetime.now(UTC)
        return MarketClock(
            timestamp=now,
            is_open=True,
            next_open=now,
            next_close=now + timedelta(hours=8),
        )

    async def list_positions(self) -> list[PositionInfo]:
        out: list[PositionInfo] = []
        for norm, pos in self._positions.items():
            price = self._current_price(pos["display_symbol"])
            qty = pos["qty"]
            avg = pos["avg_entry"]
            cost = avg * qty
            mv = price * qty
            upl = mv - cost
            uplpc = (upl / cost) if cost > 0 else 0.0
            out.append(
                PositionInfo(
                    asset_id=f"sbx-{norm}",
                    symbol=norm,
                    exchange="SANDBOX",
                    asset_class=pos["asset_class"].value,
                    qty=round(qty, 6),
                    side="long",
                    avg_entry_price=round(avg, 4),
                    market_value=round(mv, 2),
                    cost_basis=round(cost, 2),
                    unrealized_pl=round(upl, 2),
                    unrealized_plpc=round(uplpc, 4),
                    current_price=round(price, 4),
                    lastday_price=round(avg, 4),
                    change_today=round(uplpc, 4),
                )
            )
        return out

    async def get_position(self, symbol: str) -> PositionInfo:
        norm = normalize_position_symbol(symbol)
        for pos in await self.list_positions():
            if pos.symbol == norm:
                return pos
        raise BrokerNotFoundError(f"No sandbox position for '{symbol}'.")

    async def close_position(
        self,
        symbol: str,
        *,
        qty: float | None = None,
        percentage: float | None = None,
    ) -> OrderInfo:
        pos = await self.get_position(symbol)
        sell_qty = pos.qty
        if qty is not None:
            sell_qty = min(pos.qty, qty)
        elif percentage is not None:
            sell_qty = pos.qty * (percentage / 100.0)
        raw_pos = self._positions[pos.symbol]
        req = OrderRequest(
            symbol=raw_pos["display_symbol"],
            side=OrderSide.SELL,
            qty=sell_qty,
            time_in_force="gtc" if raw_pos["asset_class"] == AssetClass.CRYPTO else "day",
        )
        return await self.submit_order(req)

    async def close_all_positions(self, cancel_orders: bool = True) -> list[dict[str, Any]]:
        if cancel_orders:
            await self.cancel_all_orders()
        closed: list[dict[str, Any]] = []
        for sym in list(self._positions.keys()):
            order = await self.close_position(sym)
            closed.append({"symbol": sym, "order_id": order.id, "status": 200})
        return closed

    async def list_orders(
        self,
        *,
        status: OrderStatusFilter = OrderStatusFilter.OPEN,
        limit: int = 50,
        symbols: list[str] | None = None,
    ) -> list[OrderInfo]:
        orders = list(reversed(self._orders.values()))
        if status == OrderStatusFilter.OPEN:
            orders = [o for o in orders if o.status in ("new", "accepted", "partially_filled")]
        elif status == OrderStatusFilter.CLOSED:
            orders = [o for o in orders if o.status in ("filled", "canceled")]
        if symbols:
            wanted = {s.strip().upper() for s in symbols}
            orders = [o for o in orders if o.symbol in wanted]
        return orders[:limit]

    async def get_order(self, order_id: str) -> OrderInfo:
        order = self._orders.get(order_id)
        if order is None:
            raise BrokerNotFoundError(f"Sandbox order '{order_id}' not found.")
        return order

    async def submit_order(self, order: OrderRequest) -> OrderInfo:
        now = datetime.now(UTC)
        cls = detect_asset_class(order.symbol)
        price = order.limit_price or self._current_price(order.symbol)
        qty = order.qty if order.qty is not None else ((order.notional or 0.0) / price)
        notional = qty * price
        norm = normalize_position_symbol(order.symbol)
        order_id = f"sbx-{uuid4().hex[:10]}"

        is_market = order.type.value == "market"
        status_str = "filled" if is_market else "new"

        if is_market:
            if order.side == OrderSide.BUY:
                self._cash -= notional
                existing = self._positions.get(norm)
                if existing:
                    total_qty = existing["qty"] + qty
                    avg = ((existing["avg_entry"] * existing["qty"]) + notional) / total_qty
                    existing["qty"] = total_qty
                    existing["avg_entry"] = avg
                else:
                    self._positions[norm] = {
                        "display_symbol": order.symbol,
                        "asset_class": cls,
                        "qty": qty,
                        "avg_entry": price,
                    }
            else:
                existing = self._positions.get(norm)
                sell_qty = min(existing["qty"], qty) if existing else qty
                self._cash += sell_qty * price
                if existing:
                    rem = existing["qty"] - sell_qty
                    if rem <= 1e-8:
                        self._positions.pop(norm, None)
                    else:
                        existing["qty"] = rem

        info = OrderInfo(
            id=order_id,
            client_order_id=order.client_order_id or order_id,
            created_at=now,
            updated_at=now,
            submitted_at=now,
            filled_at=now if is_market else None,
            symbol=order.symbol,
            asset_class=cls.value,
            qty=round(qty, 6),
            notional=round(notional, 2) if order.notional is not None else None,
            filled_qty=round(qty, 6) if is_market else 0.0,
            filled_avg_price=round(price, 4) if is_market else None,
            type=order.type.value,
            side=order.side.value,
            time_in_force=order.time_in_force.value,
            limit_price=order.limit_price,
            stop_price=order.stop_price,
            status=status_str,
        )
        self._orders[order_id] = info
        return info

    async def cancel_order(self, order_id: str) -> None:
        order = self._orders.get(order_id)
        if order is None:
            raise BrokerNotFoundError(f"Sandbox order '{order_id}' not found.")
        order.status = "canceled"

    async def cancel_all_orders(self) -> list[dict[str, Any]]:
        cancelled: list[dict[str, Any]] = []
        for o in self._orders.values():
            if o.status in ("new", "accepted"):
                o.status = "canceled"
                cancelled.append({"id": o.id, "status": 200})
        return cancelled

    async def get_latest_quote(
        self,
        symbol: str,
        asset_class: AssetClass | None = None,
    ) -> QuoteInfo:
        sym = symbol.strip().upper()
        cls = detect_asset_class(sym, asset_class)
        price = self._current_price(sym)
        spread = max(0.01, price * 0.0004)
        return QuoteInfo(
            symbol=sym,
            asset_class=cls,
            timestamp=datetime.now(UTC),
            bid_price=round(price - spread / 2, 4),
            bid_size=100.0,
            ask_price=round(price + spread / 2, 4),
            ask_size=100.0,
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
        bars = generate_synthetic_bars(sym, timeframe, count=limit, seed_offset=self._tick_step)
        if sort == "desc":
            bars = list(reversed(bars))
        return BarsResponse(symbol=sym, asset_class=cls, timeframe=timeframe, bars=bars)

    async def _load_tradable_assets(self) -> list[AssetInfo]:
        return list(SANDBOX_ASSETS)
