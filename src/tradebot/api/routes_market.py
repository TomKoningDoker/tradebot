from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from tradebot.api.deps import BrokerDep, ContainerDep
from tradebot.broker.client import detect_asset_class
from tradebot.broker.exceptions import BrokerError
from tradebot.broker.models import AssetClass, AssetInfo, BarInfo, BarsResponse, QuoteInfo
from tradebot.engine.rule_runner import fetch_recent_bars
from tradebot.engine.simulator import generate_synthetic_bars
from tradebot.indicators.ema import ActionMode, SignalPoint, TriggerRule, evaluate_ema_signals

router = APIRouter(prefix="/market", tags=["market"])


class IndicatorSeriesResponse(BaseModel):
    symbol: str
    asset_class: AssetClass
    timeframe: str
    ema_period: int
    data_source: str
    bars: list[BarInfo]
    ema: list[float | None]
    signals: list[SignalPoint]


@router.get("/assets", response_model=list[AssetInfo])
async def search_assets(
    broker: BrokerDep,
    q: Annotated[str, Query(description="Ticker or company/ETF name search")] = "",
    asset_class: Annotated[AssetClass | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> list[AssetInfo]:
    return await broker.search_assets(q, asset_class=asset_class, limit=limit)


@router.get("/quote/{symbol:path}", response_model=QuoteInfo)
async def get_latest_quote(
    symbol: str,
    broker: BrokerDep,
    asset_class: Annotated[AssetClass | None, Query()] = None,
) -> QuoteInfo:
    return await broker.get_latest_quote(symbol, asset_class=asset_class)


@router.get("/bars/{symbol:path}", response_model=BarsResponse)
async def get_bars(
    symbol: str,
    broker: BrokerDep,
    timeframe: Annotated[str, Query(examples=["1Min", "5Min", "1Hour", "1Day"])] = "1Day",
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
    asset_class: Annotated[AssetClass | None, Query()] = None,
) -> BarsResponse:
    return await broker.get_bars(
        symbol,
        timeframe=timeframe,
        limit=limit,
        start=start,
        end=end,
        asset_class=asset_class,
    )


@router.get("/indicators/{symbol:path}", response_model=IndicatorSeriesResponse)
async def get_indicator_series(
    symbol: str,
    container: ContainerDep,
    timeframe: Annotated[str, Query()] = "30Min",
    ema_period: Annotated[int, Query(ge=2, le=300)] = 21,
    trigger_rule: Annotated[TriggerRule, Query()] = TriggerRule.TOUCH,
    action_mode: Annotated[ActionMode, Query()] = ActionMode.BOTH,
    tolerance_pct: Annotated[float, Query(ge=0.0, le=10.0)] = 0.15,
    cooldown_bars: Annotated[int, Query(ge=1, le=100)] = 2,
    limit: Annotated[int, Query(ge=20, le=500)] = 90,
    use_synthetic: Annotated[bool, Query()] = False,
    asset_class: Annotated[AssetClass | None, Query()] = None,
) -> IndicatorSeriesResponse:
    sym = symbol.strip().upper()
    cls = detect_asset_class(sym, asset_class)
    fetch_count = min(1000, limit + ema_period * 3)

    data_source = "synthetic" if (use_synthetic or container.sandbox_mode) else "alpaca"
    bars: list[BarInfo] = []

    if use_synthetic:
        bars = generate_synthetic_bars(sym, timeframe, count=fetch_count)
    else:
        try:
            bars = await fetch_recent_bars(
                container.broker,
                symbol=sym,
                timeframe=timeframe,
                limit=fetch_count,
                asset_class=cls,
            )
        except BrokerError:
            bars = []

        if len(bars) < ema_period + 2:
            bars = generate_synthetic_bars(sym, timeframe, count=fetch_count)
            data_source = "synthetic"

    ema_full, sig_full = evaluate_ema_signals(
        bars,
        period=ema_period,
        trigger=trigger_rule,
        action=action_mode,
        tolerance_pct=tolerance_pct,
        cooldown_bars=cooldown_bars,
    )

    offset = max(0, len(bars) - limit)
    trimmed_bars = bars[offset:]
    trimmed_ema = ema_full[offset:]
    trimmed_signals = [
        SignalPoint(
            index=s.index - offset,
            timestamp=s.timestamp,
            side=s.side,
            price=s.price,
            ema=s.ema,
            reason=s.reason,
        )
        for s in sig_full
        if s.index >= offset
    ]

    return IndicatorSeriesResponse(
        symbol=sym,
        asset_class=cls,
        timeframe=timeframe,
        ema_period=ema_period,
        data_source=data_source,
        bars=trimmed_bars,
        ema=trimmed_ema,
        signals=trimmed_signals,
    )
