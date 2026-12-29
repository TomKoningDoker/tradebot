from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AssetClass(StrEnum):
    STOCK = "us_equity"
    CRYPTO = "crypto"


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class TimeInForce(StrEnum):
    DAY = "day"
    GTC = "gtc"
    IOC = "ioc"
    FOK = "fok"
    OPG = "opg"
    CLS = "cls"


class OrderStatusFilter(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    ALL = "all"


class AccountInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    account_number: str = ""
    status: str
    currency: str = "USD"
    cash: float
    buying_power: float
    equity: float
    portfolio_value: float
    last_equity: float = 0.0
    long_market_value: float = 0.0
    short_market_value: float = 0.0
    trading_blocked: bool = False
    pattern_day_trader: bool = False
    daytrade_count: int = 0
    paper: bool = True


class MarketClock(BaseModel):
    model_config = ConfigDict(extra="ignore")

    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


class PositionInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    asset_id: str = ""
    symbol: str
    exchange: str = ""
    asset_class: str = "us_equity"
    qty: float
    side: str = "long"
    avg_entry_price: float
    market_value: float
    cost_basis: float
    unrealized_pl: float
    unrealized_plpc: float
    current_price: float
    lastday_price: float = 0.0
    change_today: float = 0.0


class OrderRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=20, examples=["AAPL", "BTC/USD"])
    side: OrderSide
    type: OrderType = OrderType.MARKET
    time_in_force: TimeInForce = TimeInForce.DAY
    qty: float | None = Field(default=None, gt=0)
    notional: float | None = Field(default=None, gt=0)
    limit_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    extended_hours: bool = False
    client_order_id: str | None = Field(default=None, max_length=48)

    @model_validator(mode="after")
    def _validate_fields(self) -> OrderRequest:
        self.symbol = self.symbol.strip().upper()
        if (self.qty is None) == (self.notional is None):
            raise ValueError("Provide exactly one of 'qty' or 'notional'.")
        if self.type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and self.limit_price is None:
            raise ValueError(f"'limit_price' is required for {self.type.value} orders.")
        if self.type in (OrderType.STOP, OrderType.STOP_LIMIT) and self.stop_price is None:
            raise ValueError(f"'stop_price' is required for {self.type.value} orders.")
        if self.notional is not None and self.type != OrderType.MARKET:
            raise ValueError("Notional orders are only supported for market orders.")
        if "/" in self.symbol and self.time_in_force not in (TimeInForce.GTC, TimeInForce.IOC):
            raise ValueError("Crypto orders require time_in_force 'gtc' or 'ioc'.")
        return self

    def to_alpaca_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "symbol": self.symbol,
            "side": self.side.value,
            "type": self.type.value,
            "time_in_force": self.time_in_force.value,
        }
        if self.qty is not None:
            payload["qty"] = str(self.qty)
        if self.notional is not None:
            payload["notional"] = str(round(self.notional, 2))
        if self.limit_price is not None:
            payload["limit_price"] = str(self.limit_price)
        if self.stop_price is not None:
            payload["stop_price"] = str(self.stop_price)
        if self.extended_hours:
            payload["extended_hours"] = True
        if self.client_order_id:
            payload["client_order_id"] = self.client_order_id
        return payload


class OrderInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    client_order_id: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    submitted_at: datetime | None = None
    filled_at: datetime | None = None
    symbol: str
    asset_class: str = "us_equity"
    qty: float | None = None
    notional: float | None = None
    filled_qty: float = 0.0
    filled_avg_price: float | None = None
    type: str = Field(default="market", alias="type")
    side: str
    time_in_force: str
    limit_price: float | None = None
    stop_price: float | None = None
    status: str


class QuoteInfo(BaseModel):
    symbol: str
    asset_class: AssetClass
    timestamp: datetime
    bid_price: float
    bid_size: float
    ask_price: float
    ask_size: float


class BarInfo(BaseModel):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    trade_count: int | None = None
    vwap: float | None = None


class BarsResponse(BaseModel):
    symbol: str
    asset_class: AssetClass
    timeframe: str
    bars: list[BarInfo]


class AssetInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    symbol: str
    name: str = ""
    asset_class: AssetClass = AssetClass.STOCK
    exchange: str = ""
    tradable: bool = True
    fractionable: bool = False
