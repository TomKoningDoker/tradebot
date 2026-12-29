from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from tradebot.api.deps import ContainerDep
from tradebot.broker.exceptions import BrokerError
from tradebot.broker.sandbox import SandboxBrokerClient
from tradebot.engine.rule_runner import EvaluationResult, fetch_recent_bars
from tradebot.engine.simulator import SimulationResult, generate_synthetic_bars, run_backtest
from tradebot.storage.db import (
    ActivityLogEntry,
    StrategyRule,
    StrategyRuleCreate,
    StrategyRuleUpdate,
)

router = APIRouter(tags=["strategies & simulation"])


class SimulateRequest(BaseModel):
    bars: int = Field(default=160, ge=30, le=1000)
    initial_equity: float = Field(default=100_000.0, gt=0)
    use_synthetic: bool = False


class SandboxTickRequest(BaseModel):
    steps: int = Field(default=1, ge=1, le=50)
    evaluate_enabled: bool = True


@router.get("/strategies", response_model=list[StrategyRule])
async def list_strategies(container: ContainerDep) -> list[StrategyRule]:
    return container.store.list_rules()


@router.post("/strategies", response_model=StrategyRule, status_code=status.HTTP_201_CREATED)
async def create_strategy(
    body: StrategyRuleCreate,
    container: ContainerDep,
) -> StrategyRule:
    rule = container.store.create_rule(body)
    container.store.add_log(
        event_type="rule_created",
        rule_id=rule.id,
        symbol=rule.symbol,
        message=f"Created rule '{rule.name}' ({rule.symbol} {rule.timeframe} EMA({rule.ema_period})).",
    )
    await container.hub.broadcast("rule_updated", rule.model_dump(mode="json"))
    return rule


@router.get("/strategies/{rule_id}", response_model=StrategyRule)
async def get_strategy(rule_id: str, container: ContainerDep) -> StrategyRule:
    rule = container.store.get_rule(rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategy rule not found.")
    return rule


@router.patch("/strategies/{rule_id}", response_model=StrategyRule)
async def update_strategy(
    rule_id: str,
    body: StrategyRuleUpdate,
    container: ContainerDep,
) -> StrategyRule:
    rule = container.store.update_rule(rule_id, body)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategy rule not found.")
    await container.hub.broadcast("rule_updated", rule.model_dump(mode="json"))
    return rule


@router.delete("/strategies/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_strategy(rule_id: str, container: ContainerDep) -> Response:
    deleted = container.store.delete_rule(rule_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategy rule not found.")
    await container.hub.broadcast("rule_deleted", {"id": rule_id})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/strategies/{rule_id}/evaluate", response_model=EvaluationResult)
async def evaluate_strategy_now(
    rule_id: str,
    container: ContainerDep,
) -> EvaluationResult:
    rule = container.store.get_rule(rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategy rule not found.")
    return await container.rule_runner.evaluate_rule(container.engine, rule, manual_trigger=True)


@router.post("/strategies/{rule_id}/simulate", response_model=SimulationResult)
async def simulate_strategy(
    rule_id: str,
    container: ContainerDep,
    body: SimulateRequest | None = None,
) -> SimulationResult:
    rule = container.store.get_rule(rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategy rule not found.")

    req = body or SimulateRequest()
    fetch_count = min(1000, req.bars + rule.ema_period * 2)
    data_source = "synthetic" if (req.use_synthetic or container.sandbox_mode) else "alpaca"
    bars = []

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
        if len(bars) < rule.ema_period + 5:
            bars = generate_synthetic_bars(rule.symbol, rule.timeframe, count=fetch_count)
            data_source = "synthetic"

    return run_backtest(
        rule,
        bars,
        initial_equity=req.initial_equity,
        data_source=data_source,
    )


@router.get("/logs", response_model=list[ActivityLogEntry])
async def list_activity_logs(
    container: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ActivityLogEntry]:
    return container.store.list_logs(limit=limit)


@router.post("/sandbox/tick")
async def sandbox_tick(
    container: ContainerDep,
    body: SandboxTickRequest | None = None,
) -> dict[str, Any]:
    if not isinstance(container.broker, SandboxBrokerClient):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sandbox tick is only available when running in Sandbox Test Mode (--demo).",
        )
    req = body or SandboxTickRequest()
    step = container.broker.advance_tick(req.steps)
    evaluations: list[dict[str, Any]] = []
    if req.evaluate_enabled:
        for rule in container.store.list_rules():
            if rule.enabled:
                ev = await container.rule_runner.evaluate_rule(
                    container.engine,
                    rule,
                    manual_trigger=False,
                )
                evaluations.append(ev.model_dump(mode="json"))
    await container.hub.broadcast("sandbox_tick", {"step": step, "evaluations": evaluations})
    return {"step": step, "evaluations": evaluations}
