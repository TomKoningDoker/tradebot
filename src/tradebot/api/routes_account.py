from __future__ import annotations

from fastapi import APIRouter

from tradebot.api.deps import BrokerDep
from tradebot.broker.models import AccountInfo, MarketClock

router = APIRouter(tags=["account"])


@router.get("/account", response_model=AccountInfo)
async def get_account(broker: BrokerDep) -> AccountInfo:
    return await broker.get_account()


@router.get("/clock", response_model=MarketClock)
async def get_clock(broker: BrokerDep) -> MarketClock:
    return await broker.get_clock()
