from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from tradebot.api.deps import ContainerDep
from tradebot.engine.base import BotStatus
from tradebot.risk.guard import RiskStatus

router = APIRouter(tags=["bot & risk"])


class StartBotRequest(BaseModel):
    strategy: str | None = None


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str | None = None
    cancel_open_orders: bool = False


class KillSwitchResponse(BaseModel):
    risk: RiskStatus
    cancelled_orders_count: int = 0


@router.get("/bot/status", response_model=BotStatus)
async def get_bot_status(container: ContainerDep) -> BotStatus:
    return container.engine.status(stream_connected=container.stream.connected)


@router.post("/bot/start", response_model=BotStatus)
async def start_bot(
    container: ContainerDep,
    body: StartBotRequest | None = None,
) -> BotStatus:
    strategy_name = body.strategy if body else None
    try:
        await container.engine.start(strategy_name=strategy_name)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    bot_status = container.engine.status(stream_connected=container.stream.connected)
    await container.hub.broadcast("bot_status", bot_status.model_dump(mode="json"))
    return bot_status


@router.post("/bot/stop", response_model=BotStatus)
async def stop_bot(container: ContainerDep) -> BotStatus:
    await container.engine.stop()
    bot_status = container.engine.status(stream_connected=container.stream.connected)
    await container.hub.broadcast("bot_status", bot_status.model_dump(mode="json"))
    return bot_status


@router.get("/risk/status", response_model=RiskStatus)
async def get_risk_status(container: ContainerDep) -> RiskStatus:
    return container.risk.status()


@router.post("/risk/kill-switch", response_model=KillSwitchResponse)
async def toggle_kill_switch(
    body: KillSwitchRequest,
    container: ContainerDep,
) -> KillSwitchResponse:
    risk_status = container.risk.set_kill_switch(body.active, reason=body.reason)
    cancelled = 0
    if body.active:
        await container.engine.stop()
        await container.dual_ema_runner.stop()
        if body.cancel_open_orders and container.broker.is_configured:
            result = await container.broker.cancel_all_orders()
            cancelled = len(result)
    await container.hub.broadcast("risk_status", risk_status.model_dump(mode="json"))
    return KillSwitchResponse(risk=risk_status, cancelled_orders_count=cancelled)
