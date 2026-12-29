from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from tradebot.api.deps import ContainerDep
from tradebot.broker.client import detect_asset_class
from tradebot.broker.exceptions import BrokerError
from tradebot.broker.models import AssetClass, BarInfo
from tradebot.engine.dual_ema_runner import (
    DualEmaEvaluation,
    DualEmaSimResult,
    run_dual_ema_backtest,
)
from tradebot.engine.rule_runner import fetch_recent_bars
from tradebot.engine.simulator import generate_synthetic_bars
from tradebot.indicators.dual_ema import (
    DualEmaSignal,
    SlopeDirection,
    evaluate_dual_ema_signals,
)
from tradebot.storage.dual_ema_store import (
    DualEmaRule,
    DualEmaRuleCreate,
    DualEmaRuleUpdate,
)

router = APIRouter(prefix="/dual-ema", tags=["21/89 EMA strategy"])


class DualEmaChartResponse(BaseModel):
    symbol: str
    asset_class: AssetClass
    timeframe: str
    fast_ema_period: int
    slow_ema_period: int
    slope_lookback: int
    stop_points: float
    slope_direction: SlopeDirection
    slow_slope: float
    data_source: str
    bars: list[BarInfo]
    fast_ema: list[float | None]
    slow_ema: list[float | None]
    signals: list[DualEmaSignal]


class DualEmaSimulateRequest(BaseModel):
    bars: int = Field(default=220, ge=100, le=1000)
    initial_equity: float = Field(default=100_000.0, gt=0)
    use_synthetic: bool = False


@router.get("/rules", response_model=list[DualEmaRule])
async def list_dual_ema_rules(container: ContainerDep) -> list[DualEmaRule]:
    return container.dual_ema_store.list_rules()


@router.post("/rules", response_model=DualEmaRule, status_code=status.HTTP_201_CREATED)
async def create_dual_ema_rule(
    body: DualEmaRuleCreate,
    container: ContainerDep,
) -> DualEmaRule:
    rule = container.dual_ema_store.create_rule(body)
    if rule.enabled:
        container.dual_ema_runner.ensure_running_if_needed()
    await container.hub.broadcast("dual_ema_updated", rule.model_dump(mode="json"))
    return rule


@router.patch("/rules/{rule_id}", response_model=DualEmaRule)
async def update_dual_ema_rule(
    rule_id: str,
    body: DualEmaRuleUpdate,
    container: ContainerDep,
) -> DualEmaRule:
    rule = container.dual_ema_store.update_rule(rule_id, body)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="21/89 EMA rule not found.")
    if rule.enabled:
        container.dual_ema_runner.ensure_running_if_needed()
    elif not any(r.enabled for r in container.dual_ema_store.list_rules()):
        await container.dual_ema_runner.stop()
    await container.hub.broadcast("dual_ema_updated", rule.model_dump(mode="json"))
    return rule


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dual_ema_rule(rule_id: str, container: ContainerDep) -> Response:
    deleted = container.dual_ema_store.delete_rule(rule_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="21/89 EMA rule not found.")
    if not any(r.enabled for r in container.dual_ema_store.list_rules()):
        await container.dual_ema_runner.stop()
    await container.hub.broadcast("dual_ema_deleted", {"id": rule_id})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/rules/{rule_id}/evaluate", response_model=DualEmaEvaluation)
async def evaluate_dual_ema_now(
    rule_id: str,
    container: ContainerDep,
) -> DualEmaEvaluation:
    rule = container.dual_ema_store.get_rule(rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="21/89 EMA rule not found.")
    return await container.dual_ema_runner.evaluate_rule(rule, manual_trigger=True)


@router.post("/rules/{rule_id}/simulate", response_model=DualEmaSimResult)
async def simulate_dual_ema(
    rule_id: str,
    container: ContainerDep,
    body: DualEmaSimulateRequest | None = None,
) -> DualEmaSimResult:
    rule = container.dual_ema_store.get_rule(rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="21/89 EMA rule not found.")

    req = body or DualEmaSimulateRequest()
    fetch_count = min(1000, max(req.bars, rule.slow_ema_period * 3 + 40))
    data_source = "synthetic" if (req.use_synthetic or container.sandbox_mode) else "alpaca"
    bars: list[BarInfo] = []

    if req.use_synthetic:
        bars = generate_synthetic_bars(rule.symbol, rule.timeframe, count=fetch_count)
    else:
        try:
            bars = await fetch_recent_bars(
                container.broker,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                limit=fetch_count,
                asset_class=rule.asset_class,
            )
        except BrokerError:
            bars = []
        if len(bars) < rule.slow_ema_period + rule.slope_lookback + 5:
            bars = generate_synthetic_bars(rule.symbol, rule.timeframe, count=fetch_count)
            data_source = "synthetic"

    return run_dual_ema_backtest(
        rule,
        bars,
        initial_equity=req.initial_equity,
        data_source=data_source,
    )


@router.get("/chart/{symbol:path}", response_model=DualEmaChartResponse)
async def get_dual_ema_chart(
    symbol: str,
    container: ContainerDep,
    timeframe: Annotated[str, Query()] = "30Min",
    fast_ema_period: Annotated[int, Query(ge=2, le=200)] = 21,
    slow_ema_period: Annotated[int, Query(ge=5, le=400)] = 89,
    slope_lookback: Annotated[int, Query(ge=1, le=30)] = 3,
    tolerance_pct: Annotated[float, Query(ge=0.0, le=10.0)] = 0.15,
    stop_points: Annotated[float, Query(ge=0.0)] = 20.0,
    cooldown_bars: Annotated[int, Query(ge=1, le=100)] = 2,
    limit: Annotated[int, Query(ge=30, le=400)] = 100,
    use_synthetic: Annotated[bool, Query()] = False,
    asset_class: Annotated[AssetClass | None, Query()] = None,
) -> DualEmaChartResponse:
    sym = symbol.strip().upper()
    cls = detect_asset_class(sym, asset_class)
    fetch_count = min(1000, limit + slow_ema_period * 3 + slope_lookback)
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
        if len(bars) < slow_ema_period + slope_lookback + 2:
            bars = generate_synthetic_bars(sym, timeframe, count=fetch_count)
            data_source = "synthetic"

    fast_full, slow_full, slope_dir, slow_slope, sig_full = evaluate_dual_ema_signals(
        bars,
        fast_period=fast_ema_period,
        slow_period=slow_ema_period,
        slope_lookback=slope_lookback,
        tolerance_pct=tolerance_pct,
        stop_points=stop_points,
        cooldown_bars=cooldown_bars,
    )

    offset = max(0, len(bars) - limit)
    trimmed_signals = [
        DualEmaSignal(
            index=s.index - offset,
            timestamp=s.timestamp,
            side=s.side,
            price=s.price,
            fast_ema=s.fast_ema,
            slow_ema=s.slow_ema,
            slow_slope=s.slow_slope,
            slope_direction=s.slope_direction,
            stop_price=s.stop_price,
            reason=s.reason,
        )
        for s in sig_full
        if s.index >= offset
    ]

    return DualEmaChartResponse(
        symbol=sym,
        asset_class=cls,
        timeframe=timeframe,
        fast_ema_period=fast_ema_period,
        slow_ema_period=slow_ema_period,
        slope_lookback=slope_lookback,
        stop_points=stop_points,
        slope_direction=slope_dir,
        slow_slope=slow_slope,
        data_source=data_source,
        bars=bars[offset:],
        fast_ema=fast_full[offset:],
        slow_ema=slow_full[offset:],
        signals=trimmed_signals,
    )
